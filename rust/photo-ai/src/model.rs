//! Model files and ONNX Runtime sessions. All model files are pinned, including the
//! read-only word table which stays on disk after the checksum pass.
use ort::session::{Session, builder::GraphOptimizationLevel};
use sha2::{Digest, Sha256};
use std::path::Path;

pub fn verified(models: &Path, (name, expected): (&str, &str)) -> Result<Vec<u8>, String> {
    let bytes = std::fs::read(models.join(name)).map_err(|_| format!("Missing model {name}"))?;
    check_digest((name, expected), &Sha256::digest(&bytes))?;
    Ok(bytes)
}

pub fn check_digest((name, expected): (&str, &str), digest: &[u8]) -> Result<(), String> {
    let digest: String = digest.iter().map(|byte| format!("{byte:02x}")).collect();
    if digest != expected {
        return Err(format!("Model checksum mismatch: {name}"));
    }
    Ok(())
}

/// A session with two threads on the library `LUMEN_ONNX_RUNTIME` names.
pub fn session(model: &[u8]) -> Result<Session, String> {
    let runtime = std::env::var_os("LUMEN_ONNX_RUNTIME").ok_or("LUMEN_ONNX_RUNTIME is not set")?;
    if std::env::var_os("ORT_DISABLE_TELEMETRY").is_none_or(|value| value != "1") {
        return Err("ORT_DISABLE_TELEMETRY=1 is required".into());
    }
    // The library allows one environment per process.
    static ENVIRONMENT: std::sync::Mutex<Option<ort::environment::Environment>> =
        std::sync::Mutex::new(None);
    let environment = {
        let mut slot = ENVIRONMENT.lock().map_err(|e| e.to_string())?;
        if slot.is_none() {
            let builder = ort::init_from(runtime).map_err(|e| e.to_string())?;
            let builder = builder.with_name("lumen-photo-ai").with_telemetry(false);
            *slot = Some(builder.build().map_err(|e| e.to_string())?);
        }
        slot.clone().ok_or("No ONNX Runtime environment")?
    };
    (|| -> ort::Result<Session> {
        Session::builder(&environment)?
            .with_optimization_level(GraphOptimizationLevel::All)?
            .with_intra_threads(2)?
            .with_inter_threads(1)?
            .with_execution_providers([ort::ep::CPU::default().build()])?
            .commit_from_memory(model)
    })()
    .map_err(|e| e.to_string())
}

/// One run with float inputs (name, shape, values); the first output's shape and values.
pub fn run(
    session: &mut Session,
    inputs: &[(&str, &[usize], &[f32])],
) -> Result<(Vec<i64>, Vec<f32>), String> {
    (|| -> ort::Result<(Vec<i64>, Vec<f32>)> {
        let mut values = Vec::new();
        for (name, shape, data) in inputs {
            let tensor = ort::value::TensorRef::from_array_view((*shape, *data))?;
            values.push((*name, ort::session::SessionInputValue::from(tensor)));
        }
        let outputs = session.run(values)?;
        let (shape, data) = outputs[0].try_extract_tensor::<f32>()?;
        Ok((shape.to_vec(), data.to_vec()))
    })()
    .map_err(|e| e.to_string())
}
