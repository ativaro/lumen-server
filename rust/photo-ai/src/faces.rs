//! Faces with dlib 20.0.1 through the shim `dlib.cpp`: frontal HOG detector on the picture enlarged
//! once, 5-point landmarks, 128 numbers of the ResNet face model. The crate's only unsafe code: the
//! one call into C++, which no safe wrapper offers at this dlib version without a build-time download.
#![allow(unsafe_code)]
use crate::pillow::Picture;
use std::{
    ffi::{CString, c_char, c_int},
    os::unix::ffi::OsStrExt,
    path::Path,
};

pub const LIMIT: usize = 100;

unsafe extern "C" {
    fn lumen_faces(
        rgb: *const u8,
        width: c_int,
        height: c_int,
        landmarks: *const c_char,
        encoder: *const c_char,
        limit: c_int,
        boxes: *mut i64,
        embeddings: *mut f32,
    ) -> c_int;
}

pub struct Face {
    /// Left, top, right, bottom: inclusive, possibly outside the picture.
    pub rectangle: [i64; 4],
    pub embedding: [f32; 128],
}

/// At most `LIMIT` faces in detection order.
pub fn detect(image: &Picture, landmarks: &Path, encoder: &Path) -> Result<Vec<Face>, String> {
    let name = |path: &Path| CString::new(path.as_os_str().as_bytes()).map_err(|e| e.to_string());
    let (landmarks, encoder) = (name(landmarks)?, name(encoder)?);
    let (width, height) = (
        c_int::try_from(image.width).map_err(|e| e.to_string())?,
        c_int::try_from(image.height).map_err(|e| e.to_string())?,
    );
    if image.channels != 3 || image.data.len() != image.width * image.height * 3 {
        return Err("Invalid picture".into());
    }
    let mut boxes = vec![[0i64; 4]; LIMIT];
    let mut embeddings = vec![[0f32; 128]; LIMIT];
    // SAFETY: `rgb` holds exactly width * height RGB pixels (checked above), both names are
    // NUL-terminated, and the shim writes at most LIMIT entries of 4 and 128 numbers into buffers
    // of exactly that size. It reads the inputs only during the call and catches every exception.
    let count = unsafe {
        lumen_faces(
            image.data.as_ptr(),
            width,
            height,
            landmarks.as_ptr(),
            encoder.as_ptr(),
            LIMIT as c_int,
            boxes.as_mut_ptr().cast(),
            embeddings.as_mut_ptr().cast(),
        )
    };
    let count = usize::try_from(count).map_err(|_| "Face models refused")?;
    let faces = boxes.into_iter().zip(embeddings).take(count);
    Ok(faces
        .map(|(rectangle, embedding)| Face {
            rectangle,
            embedding,
        })
        .collect())
}
