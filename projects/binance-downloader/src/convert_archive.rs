use std::{
    fs::{self, File},
    io::{BufRead, BufReader, BufWriter, Write},
    os::unix::fs::symlink,
    path::Path,
};

pub(super) fn convert_archive(path: &Path) -> anyhow::Result<()> {
    let mut archive = zip::ZipArchive::new(File::open(path)?)?;
    let output = path.with_extension("");
    // Publish either kind of output atomically, even over an empty file.
    let staging = tempfile::tempdir_in(output.parent().unwrap())?;
    let temp = staging.path().join("archive.zip");
    if !needs_conversion(&mut archive)? {
        symlink(path.file_name().unwrap(), &temp)?;
        fs::rename(temp, output)?;
        return Ok(());
    }

    let mut writer = zip::ZipWriter::new(BufWriter::new(File::create_new(&temp)?));

    for index in 0..archive.len() {
        let entry = archive.by_index(index)?;
        if !entry.is_file() || !entry.name()?.ends_with(".csv") {
            writer.raw_copy_file(entry)?;
            continue;
        }

        writer.start_file(entry.name()?, zip::write::SimpleFileOptions::default())?;
        let mut reader = BufReader::new(entry);
        let mut line = String::new();
        while reader.read_line(&mut line)? != 0 {
            let row = line.trim_end_matches(['\r', '\n']);
            let normalized = normalize_timestamps(row);
            writer.write_all(normalized.as_bytes())?;
            writer.write_all(&line.as_bytes()[row.len()..])?;
            line.clear();
        }
    }

    writer.finish()?.flush()?;
    fs::rename(temp, &output)?;
    Ok(())
}

fn needs_conversion(archive: &mut zip::ZipArchive<File>) -> anyhow::Result<bool> {
    for index in 0..archive.len() {
        let entry = archive.by_index(index)?;
        if entry.is_file() && entry.name()?.ends_with(".csv") {
            for line in BufReader::new(entry).lines() {
                let line = line?;
                if normalize_timestamps(&line) != line {
                    return Ok(true);
                }
            }
        }
    }
    Ok(false)
}

fn normalize_timestamps(line: &str) -> String {
    const LIMIT: u64 = 1_000_000_000_000_000;
    let mut fields: Vec<_> = line.split(',').collect();
    let Some(close) = fields.get(6) else {
        return line.to_owned();
    };
    let (Ok(open), Ok(close)) = (fields[0].parse::<u64>(), close.parse::<u64>()) else {
        return line.to_owned();
    };
    if open >= LIMIT || close >= LIMIT {
        return line.to_owned();
    }

    let start = (open * 1000).to_string();
    let end = (close * 1000 + 999).to_string();
    fields[0] = &start;
    fields[6] = &end;
    fields.join(",")
}

#[test]
fn converts_only_when_both_timestamps_are_below_limit() {
    assert_eq!(
        normalize_timestamps("1,a,b,c,d,e,2,f"),
        "1000,a,b,c,d,e,2999,f"
    );
    for line in [
        "1000000000000000,a,b,c,d,e,2",
        "1,a,b,c,d,e,1000000000000000",
    ] {
        assert_eq!(normalize_timestamps(line), line);
    }
}
