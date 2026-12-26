use anyhow::{Context, Result};
use archive::MonthlyArchive;
use std::{
    fs::File,
    io::{BufRead, BufReader, ErrorKind},
    ops::ControlFlow,
    path::Path,
};

/// Visit rows in file order. A missing archive has no rows.
pub(crate) fn visit_rows(
    root: &Path,
    symbol: &str,
    month: MonthlyArchive,
    mut visit: impl FnMut(String, i128) -> ControlFlow<()>,
) -> Result<ControlFlow<()>> {
    let stem = month.stem(symbol);
    let path = archive::monthly_kline_path(root, symbol, &format!("{stem}.zip"));
    let file = match File::open(&path) {
        Ok(file) => file,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(ControlFlow::Continue(())),
        Err(error) => return Err(error).with_context(|| format!("opening {}", path.display())),
    };
    let mut zip =
        zip::ZipArchive::new(file).with_context(|| format!("reading {}", path.display()))?;
    let csv_name = format!("{stem}.csv");
    let csv = zip
        .by_name(&csv_name)
        .with_context(|| format!("missing {csv_name} in {}", path.display()))?;
    for (index, line) in BufReader::new(csv).lines().enumerate() {
        let line_number = index + 1;
        let line = line.with_context(|| format!("reading {csv_name} line {line_number}"))?;
        let timestamp = line
            .split(',')
            .next()
            .unwrap_or_default()
            .parse::<i128>()
            .with_context(|| {
                format!("invalid opening timestamp in {csv_name} line {line_number}")
            })?;
        if visit(line, timestamp).is_break() {
            return Ok(ControlFlow::Break(()));
        }
    }
    Ok(ControlFlow::Continue(()))
}
