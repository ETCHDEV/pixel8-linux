// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <cstddef>
#include <cstdint>
#include <span>

/* A picture with interleaved chroma, red first (NV21) */
struct Nv21 {
	const uint8_t *y;
	const uint8_t *vu;
	uint32_t strideY;
	uint32_t strideVu;
	uint32_t width;		/* both even */
	uint32_t height;
};

/* Returns the size of the JPEG, 0 if it failed or does not fit */
size_t encodeJpeg(const Nv21 &in, std::span<uint8_t> out, int quality, std::span<const uint8_t> exif);
