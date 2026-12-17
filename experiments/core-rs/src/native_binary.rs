//! Verify, seal and cache native executables before passing them to a sandbox.
use crate::{Failure, fixture::Fixture};
use rustix::fs::{MemfdFlags, SealFlags, fcntl_add_seals, memfd_create};
use sha2::{Digest, Sha256};
use std::{
    fs::{File, Metadata},
    io::{Read, Seek, Write},
    os::{fd::AsRawFd, unix::fs::MetadataExt},
    path::Path,
};
pub(super) struct Pinned {
    pub name: &'static str,
    pub size: u64,
    pub sha: &'static str,
}
type Identity = (u64, u64, u64, i64, i64, i64, i64, u32);

pub(super) struct Sealed {
    identity: Identity,
    file: File,
}

fn identity(info: Metadata) -> Identity {
    (
        info.dev(),
        info.ino(),
        info.len(),
        info.mtime(),
        info.mtime_nsec(),
        info.ctime(),
        info.ctime_nsec(),
        info.mode(),
    )
}

impl Pinned {
    fn seal(&self, source: File, before: Identity) -> Result<Sealed, Failure> {
        if before.2 != self.size {
            return Err("wrong pinned binary size".into());
        }
        let mut sealed = File::from(memfd_create(
            self.name,
            MemfdFlags::CLOEXEC | MemfdFlags::ALLOW_SEALING,
        )?);
        let mut source = source.take(self.size + 1);
        let mut sha = Sha256::new();
        let mut buffer = [0; 65536];
        loop {
            let n = source.read(&mut buffer)?;
            if n == 0 {
                break;
            }
            sha.update(&buffer[..n]);
            sealed.write_all(&buffer[..n])?;
        }
        let digest = crate::lower_hex(&sha.finalize());
        if digest != self.sha || identity(source.get_ref().metadata()?) != before {
            return Err("native binary did not match its pin".into());
        }
        fcntl_add_seals(
            &sealed,
            SealFlags::WRITE | SealFlags::GROW | SealFlags::SHRINK | SealFlags::SEAL,
        )?;
        Ok(Sealed {
            identity: before,
            file: sealed,
        })
    }

    pub(super) fn executable(
        &self,
        fixture: &Fixture<'_>,
        cached: &mut Option<Sealed>,
    ) -> Result<File, Failure> {
        let source = fixture
            .root()
            .subdir("native")
            .and_then(|dir| dir.open_file(self.name, self.size))
            .map_err(|_| "missing pinned binary")?;
        let before = identity(source.metadata().map_err(|_| "missing pinned binary")?);
        if cached.as_ref().is_none_or(|value| value.identity != before) {
            *cached = Some(
                self.seal(source, before)
                    .map_err(|_| "missing pinned binary")?,
            );
        }
        let file = &cached.as_ref().ok_or("missing pinned binary")?.file;
        // Opening the memfd through procfs creates a new open-file description
        // with an independent offset. The cache's sealed descriptor is never
        // rewound or shared with a running bwrap process.
        open_read_handle(file)
    }
}

fn open_read_handle(file: &File) -> Result<File, Failure> {
    File::open(format!("/proc/self/fd/{}", file.as_raw_fd()))
        .map_err(|_| "native component unavailable".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;

    #[test]
    fn reopened_sealed_memfd_handles_have_independent_offsets() {
        let mut cached = File::from(
            memfd_create(
                "mcp-lab-cache-test",
                MemfdFlags::CLOEXEC | MemfdFlags::ALLOW_SEALING,
            )
            .unwrap(),
        );
        cached.write_all(b"abcdef").unwrap();
        fcntl_add_seals(
            &cached,
            SealFlags::WRITE | SealFlags::GROW | SealFlags::SHRINK | SealFlags::SEAL,
        )
        .unwrap();

        let mut first = open_read_handle(&cached).unwrap();
        let mut second = open_read_handle(&cached).unwrap();
        drop(cached);

        let mut first_bytes = [0; 3];
        let mut second_bytes = [0; 3];
        first.read_exact(&mut first_bytes).unwrap();
        second.read_exact(&mut second_bytes).unwrap();
        assert_eq!(&first_bytes, b"abc");
        assert_eq!(&second_bytes, b"abc");
    }
}
pub(super) fn system_library(name: &str) -> Result<std::path::PathBuf, Failure> {
    [
        "/usr/lib/x86_64-linux-gnu",
        "/lib/x86_64-linux-gnu",
        "/lib64",
        "/usr/lib64",
        "/usr/lib",
    ]
    .iter()
    .map(|root| Path::new(root).join(name))
    .find(|path| path.is_file())
    .ok_or_else(|| "native component unavailable".into())
}
