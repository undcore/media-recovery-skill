// Read only the fixed synthetic fixture in the benchmark's private working directory.
use std::fs::{File, OpenOptions};
use std::io::{Read, Write, Seek, SeekFrom};
use std::time::Instant;

fn main() -> std::io::Result<()> {
    let mut src = File::open("fixture.img")?;
    let mut dst = OpenOptions::new().create_new(true).write(true).open("rust.img")?;
    let scatter = std::env::args().nth(1).unwrap() == "scatter";
    let step = if scatter { 4096 } else { 1024*1024 };
    let blocks = 32*1024*1024 / step;
    let mut buf = vec![0u8;step];
    let start = Instant::now();
    for i in 0..blocks {
        let j = if scatter { i*2053 % blocks } else { i };
        let p = SeekFrom::Start((j*step) as u64);
        src.seek(p)?;
        src.read_exact(&mut buf)?;
        dst.seek(p)?;
        dst.write_all(&buf)?;
    }
    dst.sync_all()?;
    println!("{}",start.elapsed().as_secs_f64()*1000.0);
    Ok(())
}
