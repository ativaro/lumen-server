# Choosing the local person model

Decision of 2026-10-08 after explicit approval for the model selection:
**dlib ResNet v1**, combined with dlib’s HOG face detection and the
**5-point landmark model**. The integration has since been implemented and checked with
synthetic images over the real model and task path. Broader
quality measurements with various shots remain open.

## Origin and use

- `dlib_face_recognition_resnet_model_v1.dat.bz2` and
  `shape_predictor_5_face_landmarks.dat.bz2`: the author Davis King declares his
  model weights public domain. The specific selection and training origin
  are in the [original model register](https://github.com/davisking/dlib-models).
- The dlib library uses the
  [Boost Software License 1.0](https://github.com/davisking/dlib/blob/master/dlib/LICENSE.txt).
- Do **not** use the 68-point model: its register entry names a
  restriction on commercial use because of the training data set.
- SFace was checked but not chosen here: the model directory states
  Apache-2.0; for the specific weights and training data there is an
  [open clarification request](https://github.com/opencv/opencv_zoo/issues/313).

The check describes the published statements of the makers, not a promise
about all rights to historical training images. It also does not replace a
practical quality proof on the intended photo collection.

## Connecting to Pictus and Lumen

Pictus uses `buffalo_l` with 512-dimensional ArcFace vectors
(`ai/pictus_ai.py`, `server/internal/ai/ai.go`). dlib delivers 128 dimensions.
Old vectors and thresholds must not be taken over unchanged.
In particular, Pictus’ clustering works with normalized cosine distances,
while dlib’s example path uses Euclidean distances.

Integration requirements (current evidence in entdecken.md):

1. Take weight files with immutable revision, size, SHA-256 and license proof
   into the existing local model management; no silent download
   when the photo view is opened.
2. Connect a small isolated CPU process to the existing controllable Lumen
   queue. Local image processing, no external face APIs.
3. Port the Pictus person interface and correction flows; adapt grouping to the
   new distance metric and check it with real positive and negative examples.
4. Store recalculation as new suggestions. Keep existing names and confirmed
   assignments; take over changes only after confirmation.
5. Prove revocation of rights, abort, repetition, false hits and separate private
   resource and account boundaries. The locked folder stays excluded.
