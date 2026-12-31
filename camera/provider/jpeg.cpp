// SPDX-License-Identifier: Apache-2.0
#include "jpeg.h"
#include "log.h"

#include <algorithm>
#include <csetjmp>
#include <cstdio>
#include <cstring>
#include <vector>

#include <jpeglib.h>
#include <jerror.h>
#include <libyuv/planar_functions.h>

namespace {

struct Error : jpeg_error_mgr {
	jmp_buf jump;
};

[[noreturn]] void onError(j_common_ptr c)
{
	char text[JMSG_LENGTH_MAX];

	c->err->format_message(c, text);
	ALOGE("jpeg: %s", text);
	longjmp(static_cast<Error *>(c->err)->jump, 1);
}

/* libjpeg's own memory target would get a larger buffer by itself */
struct Target : jpeg_destination_mgr {
	uint8_t *data;
	size_t size;
};

void initTarget(j_compress_ptr c)
{
	Target *t = static_cast<Target *>(c->dest);
	t->next_output_byte = t->data;
	t->free_in_buffer = t->size;
}

boolean fullTarget(j_compress_ptr c)
{
	c->err->msg_code = JERR_BUFFER_SIZE;
	c->err->error_exit(reinterpret_cast<j_common_ptr>(c));
	return FALSE;
}

} /* namespace */

size_t encodeJpeg(const Nv21 &in, std::span<uint8_t> out, int quality, std::span<const uint8_t> exif)
{
	/* The encoder takes whole blocks of 16x16 */
	const uint32_t wide = (in.width + 15) & ~15u, chroma = wide / 2;
	std::vector<uint8_t> luma(in.strideY < wide ? size_t(wide) * 16 : 0), cb(size_t(chroma) * 8), cr(size_t(chroma) * 8);
	jpeg_compress_struct c;
	Error err;
	Target target = {};

	c.err = jpeg_std_error(&err);
	err.error_exit = onError;
	if (setjmp(err.jump)) {
		jpeg_destroy_compress(&c);
		return 0;
	}
	jpeg_create_compress(&c);

	target.init_destination = initTarget;
	target.empty_output_buffer = fullTarget;
	target.term_destination = [](j_compress_ptr) {};
	target.data = out.data();
	target.size = out.size();
	c.dest = &target;

	c.image_width = in.width;
	c.image_height = in.height;
	c.input_components = 3;
	c.in_color_space = JCS_YCbCr;
	jpeg_set_defaults(&c);
	jpeg_set_quality(&c, std::clamp(quality, 1, 100), TRUE);
	c.raw_data_in = TRUE;
	c.dct_method = JDCT_ISLOW;
	c.comp_info[0].h_samp_factor = c.comp_info[0].v_samp_factor = 2;
	for (int i = 1; i < 3; i++)
		c.comp_info[i].h_samp_factor = c.comp_info[i].v_samp_factor = 1;

	jpeg_start_compress(&c, TRUE);
	if (!exif.empty() && exif.size() <= 65533)
		jpeg_write_marker(&c, JPEG_APP0 + 1, exif.data(), exif.size());

	while (c.next_scanline < c.image_height) {
		const uint32_t top = c.next_scanline;
		JSAMPROW rowsY[16], rowsCb[8], rowsCr[8];
		JSAMPARRAY rows[3] = { rowsY, rowsCb, rowsCr };

		for (uint32_t i = 0; i < 16; i++) {
			const uint8_t *src = in.y + size_t(std::min(top + i, in.height - 1)) * in.strideY;
			if (luma.empty()) {
				rowsY[i] = const_cast<uint8_t *>(src);
				continue;
			}
			uint8_t *dst = &luma[size_t(i) * wide];
			memcpy(dst, src, in.width);
			memset(dst + in.width, src[in.width - 1], wide - in.width);
			rowsY[i] = dst;
		}
		for (uint32_t i = 0; i < 8; i++) {
			const uint8_t *src = in.vu + size_t(std::min(top / 2 + i, in.height / 2 - 1)) * in.strideVu;
			uint8_t *b = &cb[size_t(i) * chroma], *r = &cr[size_t(i) * chroma];
			const uint32_t w = in.width / 2;

			libyuv::SplitUVPlane(src, 0, r, 0, b, 0, w, 1);
			memset(b + w, b[w - 1], chroma - w);
			memset(r + w, r[w - 1], chroma - w);
			rowsCb[i] = b;
			rowsCr[i] = r;
		}
		jpeg_write_raw_data(&c, rows, 16);
	}

	jpeg_finish_compress(&c);
	size_t size = target.size - target.free_in_buffer;
	jpeg_destroy_compress(&c);
	return size;
}
