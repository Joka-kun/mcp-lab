//! Verify, seal and cache native executables before passing them to a sandbox.
use crate::{Failure, fixture::Fixture};
use rustix::fs::{MemfdFlags, SealFlags, fcntl_add_seals, memfd_create};
use sha2::{Digest, Sha256};
use std::{
    fs::{File, Metadata},
    io::{Read, Write},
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
        let opened = fixture
            .root()
            .subdir("native")
            .and_then(|dir| dir.open_file(self.name, self.size))
            .or_else(|error| {
                if !fixture.is_live() || self.name != "bd" {
                    return Err(error);
                }
                use rustix::fs::{CWD, Mode, OFlags, ResolveFlags, openat2};
                let fd = openat2(
                    CWD,
                    "/opt/mcp-lab/components/beads/1.4.0/linux_amd64/bin",
                    OFlags::PATH | OFlags::DIRECTORY | OFlags::CLOEXEC,
                    Mode::empty(),
                    ResolveFlags::NO_SYMLINKS,
                )?;
                let dir = crate::fixture::Directory::from_fd(fd);
                dir.open_file(self.name, self.size)
            })
            .and_then(|source| {
                let before = identity(source.metadata()?);
                Ok((source, before))
            });
        let (source, before) = match opened {
            Ok(value) => value,
            Err(_) => {
                *cached = None;
                return Err("missing pinned binary".into());
            }
        };
        if cached.as_ref().is_none_or(|value| value.identity != before) {
            // Release the obsolete cache before copying a replacement. Existing
            // independently opened handles still own their sealed image.
            *cached = None;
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;

    #[test]
    fn unavailable_or_changed_binary_evicts_stale_cache() -> Result<(), Failure> {
        use std::{fs, os::unix::fs::PermissionsExt};

        let root =
            std::env::temp_dir().join(format!("mcp-lab-native-cache-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&root)?;
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700))?;
        let result = (|| -> Result<(), Failure> {
            let native = root.join("native");
            fs::create_dir(&native)?;
            let path = native.join("test-bin");
            fs::write(&path, b"abc")?;
            let fixture = Fixture::open_disposable(&root, false)?;
            let pin = Pinned {
                name: "test-bin",
                size: 3,
                sha: "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            };
            let mut cached = None;
            let mut active = pin.executable(&fixture, &mut cached)?;
            assert!(cached.is_some());

            fs::remove_file(&path)?;
            assert!(pin.executable(&fixture, &mut cached).is_err());
            assert!(
                cached.is_none(),
                "missing source retained a stale sealed image"
            );
            // An already issued handle remains usable after cache eviction.
            let mut bytes = Vec::new();
            active.read_to_end(&mut bytes)?;
            assert_eq!(bytes, b"abc");

            fs::write(&path, b"abc")?;
            drop(pin.executable(&fixture, &mut cached)?);
            fs::write(&path, b"xyz")?;
            assert!(pin.executable(&fixture, &mut cached).is_err());
            assert!(
                cached.is_none(),
                "failed reseal retained a stale sealed image"
            );

            fs::write(&path, b"abc")?;
            let mut valid = pin.executable(&fixture, &mut cached)?;
            bytes.clear();
            valid.read_to_end(&mut bytes)?;
            assert_eq!(bytes, b"abc");
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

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
