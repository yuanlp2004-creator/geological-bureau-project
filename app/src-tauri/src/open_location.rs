use std::path::{Path, PathBuf};

/// One location for every open dialog, stored with application data, never beside source files.
pub struct OpenLocation {
    preferences: PathBuf,
    directory: Option<PathBuf>,
}

impl OpenLocation {
    pub fn load(data_directory: &Path) -> Self {
        let preferences = data_directory.join("open-file-location.json");
        let directory = std::fs::read(&preferences).ok()
            .and_then(|bytes| serde_json::from_slice::<PathBuf>(&bytes).ok());
        Self { preferences, directory }
    }

    pub fn directory(&self) -> Option<PathBuf> {
        // A moved or disconnected folder should not prevent opening another file.
        self.directory.as_ref().filter(|path| path.is_dir()).cloned()
    }

    /// Resolve the active profile, never a pending selection or a picker preference.
    pub fn sample_directory(&self) -> Result<PathBuf, String> {
        #[derive(serde::Deserialize)]
        struct Location { current: PathBuf }
        let root = self.preferences.parent().ok_or("数据保存位置不可用")?;
        let current = match std::fs::read(root.join("data-location.json")) {
            Ok(bytes) => serde_json::from_slice::<Location>(&bytes)
                .map_err(|_| "无法读取数据保存位置")?.current,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => root.to_path_buf(),
            Err(_) => return Err("无法读取数据保存位置".into()),
        };
        #[cfg(windows)]
        if !matches!(current.components().next(), Some(std::path::Component::Prefix(prefix))
            if matches!(prefix.kind(), std::path::Prefix::Disk(_))) {
            return Err("请选择本机数据保存位置".into());
        }
        let folder = current.join("样品工作文件");
        let expected = current.canonicalize().map_err(|_| "数据保存位置不可用")?.join("样品工作文件");
        if !current.is_absolute() || !current.join("geospectrum.sqlite3").is_file()
            || !folder.is_dir() || folder.canonicalize().as_ref().ok() != Some(&expected) {
            return Err("样品文件夹不可用，请检查数据盘和文件夹权限".into());
        }
        Ok(folder)
    }

    pub fn remember(&mut self, selected: Option<&Path>) {
        let Some(path) = selected else { return };
        let Some(directory) = (if path.is_dir() { Some(path) } else { path.parent() }) else { return };
        if !directory.is_dir() { return }
        self.directory = Some(directory.to_path_buf());
        // Preferences are best effort: a read-only profile must not discard a selected file.
        if let Some(parent) = self.preferences.parent() {
            if std::fs::create_dir_all(parent).is_ok() {
                if let Ok(bytes) = serde_json::to_vec(directory) {
                    let _ = std::fs::write(&self.preferences, bytes);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sample_directory_follows_only_the_active_database() {
        let root = std::env::temp_dir().join(format!("geospectrum-work-{}", uuid::Uuid::new_v4()));
        let state = OpenLocation::load(&root);
        let next = root.join("第二个位置");
        for base in [&root, &next] {
            std::fs::create_dir_all(base.join("样品工作文件")).unwrap();
            std::fs::write(base.join("geospectrum.sqlite3"), b"test").unwrap();
        }
        assert_eq!(state.sample_directory().unwrap(), root.join("样品工作文件"));
        for (current, pending) in [(&root, &next), (&next, &root)] {
            let location = serde_json::json!({ "current": current, "pending": pending });
            std::fs::write(root.join("data-location.json"), location.to_string()).unwrap();
            assert_eq!(state.sample_directory().unwrap(), current.join("样品工作文件"));
        }
        std::fs::remove_dir(next.join("样品工作文件")).unwrap();
        assert!(state.sample_directory().is_err());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn shares_last_selection_persists_and_keeps_location_on_cancel() {
        let root = std::env::temp_dir().join(format!("geospectrum-open-{}", uuid::Uuid::new_v4()));
        let first = root.join("方法目录甲"); let second = root.join("样品目录乙");
        std::fs::create_dir_all(&first).unwrap(); std::fs::create_dir_all(&second).unwrap();
        let mut state = OpenLocation::load(&root.join("profile"));
        assert_eq!(state.directory(), None);
        state.remember(Some(&first.join("method.mtd")));
        state.remember(Some(&second.join("queue.sam")));
        state.remember(None);
        assert_eq!(state.directory(), Some(second.clone()));
        assert_eq!(OpenLocation::load(&root.join("profile")).directory(), Some(second.clone()));
        std::fs::remove_dir(&second).unwrap();
        assert_eq!(state.directory(), None);
        state.remember(Some(&first));
        assert_eq!(state.directory(), Some(first));
        std::fs::write(root.join("profile/open-file-location.json"), b"broken").unwrap();
        assert_eq!(OpenLocation::load(&root.join("profile")).directory(), None);
        std::fs::remove_dir_all(root).unwrap();
    }
}
