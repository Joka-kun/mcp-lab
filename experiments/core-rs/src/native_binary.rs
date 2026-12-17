//! Verify, seal and cache native executables before passing them to a sandbox.
use crate::{Failure, fixture::Fixture};
use rustix::fs::{MemfdFlags, SealFlags, fcntl_add_seals, memfd_create};
use sha2::{Digest, Sha256};
use std::{
    fs::{File, Metadata},
    io::{Read, Seek, Write},
    os::unix::fs::MetadataExt,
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

    pub(super) fn executable<'a>(
        &self,
        fixture: &Fixture<'_>,
        cached: &'a mut Option<Sealed>,
    ) -> Result<&'a File, Failure> {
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
        let file = &mut cached.as_mut().ok_or("missing pinned binary")?.file;
        file.rewind().map_err(|_| "native component unavailable")?;
        Ok(file)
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
