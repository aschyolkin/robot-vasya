// Адаптер штатного извлекателя признаков GigaEdge SDK для локального стенда.
#include "melspec_extractor.h"
#include <algorithm>
#include <vector>

extern "C" int features(const float *pcm, int size, float *out, int capacity, int asr_mode) {
    if (size < 320) return 0;
    asr::FeatureParams p;
    p.frame_size_ms = 20;
    p.num_filterbank_chans = 64;
    p.high_freq_filterbank = 8000;
    p.window_type = asr::WindowType::HANNING;
    p.normalize_gain = p.use_energy = p.raw_energy = p.zero_mean_frame = false;
    p.use_power = p.is_window_periodic = asr_mode != 0;
    if (asr_mode) {
        p.nfft = 320;
        p.freq_scale = asr::FrequencyScale::MELHTK;
        p.preem_coef = 0;
        p.log_floor = 1e-9f;
    } else {
        p.dither_val = 1e-8f;
    }
    asr::MelSpecExtractor extractor(p);
    auto result = extractor.GetFeatures(std::vector<float>(pcm, pcm + size));
    if (result.size() > static_cast<size_t>(capacity)) return -1;
    std::copy(result.begin(), result.end(), out);
    return static_cast<int>(result.size());
}
