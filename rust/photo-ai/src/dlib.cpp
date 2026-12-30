// The calls dlib's own Python binding makes for `detector(image, 1)`, `shape_predictor(image, box)`
// and `face_recognition_model_v1.compute_face_descriptor(image, shape)` (dlib 20.0.1,
// tools/python/src: simple_object_detector_py.h, shape_predictor.cpp, face_recognition.cpp), behind
// a C interface. No logic of its own; no C++ exception leaves it.
#include <dlib/dnn.h>
#include <dlib/image_processing.h>
#include <dlib/image_processing/frontal_face_detector.h>
#include <dlib/image_transforms.h>

using namespace dlib;

// The network of dlib_face_recognition_resnet_model_v1.dat, as face_recognition.cpp declares it.
template <template <int, template <typename> class, int, typename> class block, int N, template <typename> class BN, typename SUBNET>
using residual = add_prev1<block<N, BN, 1, tag1<SUBNET>>>;
template <template <int, template <typename> class, int, typename> class block, int N, template <typename> class BN, typename SUBNET>
using residual_down = add_prev2<avg_pool<2, 2, 2, 2, skip1<tag2<block<N, BN, 2, tag1<SUBNET>>>>>>;
template <int N, template <typename> class BN, int stride, typename SUBNET>
using block = BN<con<N, 3, 3, 1, 1, relu<BN<con<N, 3, 3, stride, stride, SUBNET>>>>>;
template <int N, typename SUBNET> using ares = relu<residual<block, N, affine, SUBNET>>;
template <int N, typename SUBNET> using ares_down = relu<residual_down<block, N, affine, SUBNET>>;
template <typename SUBNET> using alevel0 = ares_down<256, SUBNET>;
template <typename SUBNET> using alevel1 = ares<256, ares<256, ares_down<256, SUBNET>>>;
template <typename SUBNET> using alevel2 = ares<128, ares<128, ares_down<128, SUBNET>>>;
template <typename SUBNET> using alevel3 = ares<64, ares<64, ares<64, ares_down<64, SUBNET>>>>;
template <typename SUBNET> using alevel4 = ares<32, ares<32, ares<32, SUBNET>>>;
using anet_type = loss_metric<fc_no_bias<128, avg_pool_everything<alevel0<alevel1<alevel2<alevel3<alevel4<
    max_pool<3, 3, 2, 2, relu<affine<con<32, 7, 7, 2, 2, input_rgb_image_sized<150>>>>>>>>>>>>>;

// `rgb`: height rows of width RGB pixels. Writes at most `limit` faces in detection order: four
// numbers (left, top, right, bottom; inclusive, may lie outside the picture) and 128 numbers each.
// Returns their count, or -1 when dlib refused the models or the picture.
extern "C" int lumen_faces(const unsigned char* rgb, int width, int height, const char* landmarks,
                           const char* encoder, int limit, long long* boxes, float* embeddings) noexcept {
    try {
        matrix<rgb_pixel> image(height, width);
        for (long row = 0; row < height; ++row)
            for (long column = 0; column < width; ++column) {
                const unsigned char* pixel = rgb + 3 * (static_cast<size_t>(row) * width + column);
                image(row, column) = rgb_pixel(pixel[0], pixel[1], pixel[2]);
            }
        // One serial caller, one read-only model directory for the lifetime of the process.
        static frontal_face_detector detector = get_frontal_face_detector();
        static shape_predictor predictor;
        static anet_type net;
        static const bool loaded = [&]() {
            deserialize(landmarks) >> predictor;
            deserialize(encoder) >> net;
            return true;
        }();
        (void)loaded;
        // run_detector_with_upscale1 with upsampling 1 and threshold 0.
        pyramid_down<2> pyramid;
        array2d<rgb_pixel> larger;
        pyramid_up(image, larger, pyramid);
        std::vector<rectangle> found = detector(larger);
        int count = 0;
        for (const rectangle& upscaled : found) {
            if (count == limit) break;
            const rectangle box = pyramid.rect_down(upscaled, 1);
            const full_object_detection shape = predictor(image, box);
            // compute_face_descriptor: one chip of 150 pixels with padding 0.25, no jitter.
            std::vector<chip_details> details(1, get_face_chip_details(shape, 150, 0.25));
            dlib::array<matrix<rgb_pixel>> chips;
            extract_image_chips(image, details, chips);
            const std::vector<matrix<float, 0, 1>> descriptors = net(chips, 16);
            if (descriptors.size() != 1 || descriptors[0].size() != 128) return -1;
            boxes[4 * count] = box.left();
            boxes[4 * count + 1] = box.top();
            boxes[4 * count + 2] = box.right();
            boxes[4 * count + 3] = box.bottom();
            for (long index = 0; index < 128; ++index) embeddings[128 * count + index] = descriptors[0](index);
            ++count;
        }
        return count;
    } catch (...) {
        return -1;
    }
}
