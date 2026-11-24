//! Shared archive directory conventions for downloaders and retrievers.

use std::path::{Path, PathBuf};

/// Resolve the archive root from `ARCHIVE_BASE_PATH`, the OS data directory,
/// or the current directory, appending `binance-archive`.
pub fn default_archive_root() -> PathBuf {
    std::env::var_os("ARCHIVE_BASE_PATH")
        .map(PathBuf::from)
        .or_else(dirs::data_dir)
        .unwrap_or_else(|| PathBuf::from("."))
        .join("binance-archive")
}

/// Construct a monthly one-minute spot archive path under an archive root.
/// `symbol` and `filename` must be validated archive path components.
pub fn monthly_kline_path(archive_root: &Path, symbol: &str, filename: &str) -> PathBuf {
    archive_root
        .join("data/spot/monthly/klines")
        .join(symbol)
        .join("1m")
        .join(filename)
}

/// A calendar month used to name an archive.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct MonthlyArchive(i32, u8);

impl MonthlyArchive {
    pub fn new(year: i32, month: u32) -> Option<Self> {
        (1..=12).contains(&month).then_some(Self(year, month as u8))
    }

    pub fn year(self) -> i32 {
        self.0
    }

    pub fn stem(self, symbol: &str) -> String {
        let Self(year, month) = self;
        format!("{symbol}-1m-{year:04}-{month:02}")
    }

    pub fn through(self, last: Self) -> impl DoubleEndedIterator<Item = Self> {
        let index = |Self(year, month): Self| i64::from(year) * 12 + i64::from(month - 1);
        (index(self)..=index(last))
            .map(|index| Self(index.div_euclid(12) as i32, index.rem_euclid(12) as u8 + 1))
    }
}

/// Validate a symbol used as a path component in the archive.
pub fn valid_symbol(symbol: &str) -> bool {
    !symbol.is_empty()
        && symbol
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
}
