//! Media exports share the existing offline voice engine and its task cancellation boundary.
use crate::{
    access::Database,
    project_output_data::Output,
    project_output_render::{Artifact, FileKind},
    taskexec_engine::{Failure, Guard},
};
use serde_json::Value;

pub(crate) async fn render(
    db: &Database,
    task: &Value,
    document: &Output,
    guard: &impl Guard,
    english: bool,
) -> Result<Artifact, Failure> {
    match document {
        Output::DebateAudio(audio) | Output::Podcast(audio) | Output::Audio(audio) => {
            let mut speech = task.clone();
            let turns: Vec<String> = audio
                .content
                .sections
                .iter()
                .map(|s| {
                    if matches!(document, Output::Audio(_)) {
                        format!("{}. {}", s.heading, s.text)
                    } else {
                        s.text.clone()
                    }
                })
                .collect();
            speech["prompt"] = Value::String(turns.join("\n\n"));
            let spoken_turns = matches!(document, Output::DebateAudio(_) | Output::Podcast(_))
                .then_some(turns.as_slice());
            speech["speech_language"] = Value::String(audio.content.language.clone());
            Ok(Artifact {
                bytes: crate::taskexec_audio::render(db, &speech, guard, spoken_turns).await?,
                kind: FileKind::Wav,
            })
        }
        Output::Video(video) => video_export(db, task, video, guard).await,
        _ => crate::project_output_render::artifact(document, english)
            .map_err(|s| Failure::Shown(s.into())),
    }
}

async fn video_export(
    db: &Database,
    task: &Value,
    video: &crate::project_output_data::Payload<crate::project_output_data::Video>,
    guard: &impl Guard,
) -> Result<Artifact, Failure> {
    use std::{
        process::Stdio,
        time::{Duration, Instant},
    };
    let id = task["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or(Failure::Other)?;
    let scratch = crate::taskexec_audio::scratch("project-output-jobs", id)?;
    let root = scratch.path().to_str().ok_or(Failure::Other)?;
    let started = Instant::now();
    let binary = std::env::var("LUMEN_FFMPEG_BIN").unwrap_or_else(|_| "/usr/bin/ffmpeg".into());
    let binary = std::fs::canonicalize(binary)
        .map_err(|_| Failure::Shown("Die Videoausgabe benötigt FFmpeg auf dem Server.".into()))?;
    let program = binary.to_str().ok_or(Failure::Other)?;
    let mut part_bytes = 0u64;
    for (i, scene) in video.content.scenes.iter().enumerate() {
        guard.check().await?;
        guard
            .progress(&format!(
                "Video wird vertont: Szene {} von {} …",
                i + 1,
                video.content.scenes.len()
            ))
            .await?;
        let mut speech = task.clone();
        speech["prompt"] = Value::String(scene.narration.clone());
        speech["speech_language"] = Value::String(video.content.language.clone());
        let wav = crate::taskexec_audio::render(db, &speech, guard, None).await?;
        let duration = crate::taskexec_audio::wav_duration(&wav)
            .ok_or_else(|| Failure::Shown("Die Szenenvertonung ist ungültig.".into()))?;
        tokio::fs::write(scratch.path().join("scene.wav"), wav)
            .await
            .map_err(|_| Failure::Other)?;
        tokio::fs::write(
            scratch.path().join("scene.svg"),
            crate::project_output_render::slide_svg(scene, i, video.content.scenes.len()),
        )
        .await
        .map_err(|_| Failure::Other)?;
        let argv = vec![
            program.to_owned(),
            "-nostdin".into(),
            "-hide_banner".into(),
            "-loglevel".into(),
            "error".into(),
            "-y".into(),
            "-loop".into(),
            "1".into(),
            "-framerate".into(),
            "2".into(),
            "-i".into(),
            format!("{root}/scene.svg"),
            "-i".into(),
            format!("{root}/scene.wav"),
            "-c:v".into(),
            "libx264".into(),
            "-threads".into(),
            "2".into(),
            "-preset".into(),
            "veryfast".into(),
            "-pix_fmt".into(),
            "yuv420p".into(),
            "-c:a".into(),
            "aac".into(),
            "-shortest".into(),
            // The looped image can outlast audio while FFmpeg buffers video frames.
            "-t".into(),
            duration.to_string(),
            "-movflags".into(),
            "+faststart".into(),
            format!("{root}/part{i}.mp4"),
        ];
        crate::taskexec_audio::engine(serde_json::json!({"root":root,"binary":program,"argv":argv,"env":{"HOME":root,"LANG":"C.UTF-8"},"parent":std::process::id(),"chdir":true,"limits":{"memory":2u64<<30,"file":128u64<<20,"cpu":1800},"scope":{"read_only":["/usr/share/fonts","/etc/fonts","/var/cache/fontconfig"]}}),Stdio::null(),guard,||(started.elapsed()>Duration::from_secs(3600)).then_some("Die Videoausgabe hat das Zeitlimit erreicht."),"Die Videoszene konnte nicht kodiert werden.").await?;
        part_bytes += tokio::fs::metadata(scratch.path().join(format!("part{i}.mp4")))
            .await
            .map_err(|_| Failure::Other)?
            .len();
        if part_bytes > FileKind::Mp4.limit() as u64 {
            return Err(Failure::Shown(
                "Die Videoszenen überschreiten die zulässige Gesamtgröße.".into(),
            ));
        }
    }
    let parts = (0..video.content.scenes.len())
        .map(|i| format!("file 'part{i}.mp4'\n"))
        .collect::<String>();
    tokio::fs::write(scratch.path().join("parts.txt"), parts)
        .await
        .map_err(|_| Failure::Other)?;
    let argv = serde_json::json!([
        program,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "concat",
        "-safe",
        "1",
        "-i",
        format!("{root}/parts.txt"),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        format!("{root}/result.mp4")
    ]);
    crate::taskexec_audio::engine(serde_json::json!({"root":root,"binary":program,"argv":argv,"env":{"HOME":root,"LANG":"C.UTF-8"},"parent":std::process::id(),"chdir":true,"limits":{"memory":2u64<<30,"file":128u64<<20,"cpu":1800}}),Stdio::null(),guard,||(started.elapsed()>Duration::from_secs(3600)).then_some("Die Videoausgabe hat das Zeitlimit erreicht."),"Die Videoausgabe konnte nicht abgeschlossen werden.").await?;
    let path = scratch.path().join("result.mp4");
    let size = tokio::fs::metadata(&path)
        .await
        .map_err(|_| Failure::Other)?
        .len();
    if size == 0 || size > FileKind::Mp4.limit() as u64 {
        return Err(Failure::Shown(
            "Das Video überschreitet die zulässige Dateigröße.".into(),
        ));
    }
    guard.check().await?;
    Ok(Artifact {
        bytes: tokio::fs::read(path).await.map_err(|_| Failure::Other)?,
        kind: FileKind::Mp4,
    })
}
