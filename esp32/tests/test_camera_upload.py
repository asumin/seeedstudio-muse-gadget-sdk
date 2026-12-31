# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""camera.capture's photo saved in Muse's files (main/camera_upload.c), on the host, and the shared command that
returns its path for every camera board."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))   # its helpers, also when run from esp32/ as tests.<module>
from host_sanitizers import sanitizer_flags  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAKES = {
    "esp_heap_caps.h": """#include <stdlib.h>
#define MALLOC_CAP_SPIRAM 1
#define MALLOC_CAP_8BIT 2
#define heap_caps_malloc(n, caps) malloc(n)
#define heap_caps_free free
""",
    "esp_log.h": """#include <stdio.h>
#define ESP_LOGI(tag, ...) ((void)(tag), (void)snprintf(NULL, 0, __VA_ARGS__))
#define ESP_LOGW ESP_LOGI
""",
    "esp_timer.h": "#include <stdint.h>\nint64_t esp_timer_get_time(void);\n",
    "freertos/FreeRTOS.h": """typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(m) (void)(m)
#define portEXIT_CRITICAL(m) (void)(m)
#define pdMS_TO_TICKS(ms) (ms)
""",
    "freertos/task.h": "void vTaskDelay(int ms);\n",
    "mbedtls/base64.h": """#include <stddef.h>
#include <string.h>
static inline int mbedtls_base64_decode(unsigned char *dst, size_t cap, size_t *len, const unsigned char *src,
                                        size_t n) {
    static const char T[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    unsigned v = 0;
    int bits = 0;
    *len = 0;
    for (size_t i = 0; i < n && src[i] != '='; i++) {
        const char *p = strchr(T, src[i]);
        if (!p) return -0x2C;
        v = v << 6 | (unsigned)(p - T);
        if ((bits += 6) >= 8) {
            if (*len == cap) return -0x2A;
            dst[(*len)++] = (unsigned char)(v >> (bits -= 8));
        }
    }
    return 0;
}
""",
}


class CameraUploadTest(unittest.TestCase):
    def test_upload(self):
        with tempfile.TemporaryDirectory(prefix="camera-upload-") as name:
            fakes = Path(name) / "fakes"
            for path, text in FAKES.items():
                (fakes / path).parent.mkdir(parents=True, exist_ok=True)
                (fakes / path).write_text("#pragma once\n" + text)
            link_fakes = ROOT / "tests/link_fakes"
            exe = Path(name) / "run"
            cc = shlex.split(os.environ.get("CC", "cc"))
            # time() is the harness's, so the photo's name is known.
            (fakes / "fake_clock.h").write_text("#include <time.h>\ntime_t fake_time(time_t *t);\n#define time fake_time\n")
            r = subprocess.run([*cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", *sanitizer_flags(), "-g",
                                "-include", str(fakes / "fake_clock.h"),
                                "-I", str(fakes), "-I", str(link_fakes), "-I", str(ROOT / "main"),
                                str(ROOT / "main/camera_upload.c"), str(ROOT / "tests/camera_upload_harness.c"),
                                str(link_fakes / "cJSON.c"), "-o", str(exe)], text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = subprocess.run([str(exe)], text=True, capture_output=True, timeout=30)
            self.assertEqual((r.returncode, r.stdout), (0, "ok\n"), r.stderr)

    def test_the_shared_command_answers_as_beken_does(self):
        # main/app.c's camera_payload() itself, with the upload and the proof given.
        app = (ROOT / "main/app.c").read_text()
        code = app[app.index("static const char *camera_payload("):]
        code = code[:code.index("\n}\n") + 3]
        program = """
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "cJSON.h"
#include "camera_upload.h"
typedef uint64_t noise_ctrl_session_generation_t;
static uint32_t noise_ctrl_session_live_of(noise_ctrl_session_generation_t g) { return (uint32_t)g; }
static bool s_saved, s_proof;
static size_t s_bytes;
static bool camera_output_ok(void) { return s_proof; }
bool camera_upload(uint32_t session, const char *b64, camera_upload_t *out) {
    (void)session; (void)b64;
    *out = (camera_upload_t){.path = "workspace/devices/camera/a.jpg", .width = 640, .height = 480, .bytes = s_bytes,
                             .error = s_saved ? NULL : "no device session"};
    return s_saved;
}
""" + code + """
int main(int argc, char **argv) {
    (void)argc;
    s_saved = atoi(argv[1]);
    s_bytes = (size_t)atoi(argv[2]);
    s_proof = atoi(argv[3]);
    cJSON *p = cJSON_CreateObject();
    const char *error = camera_payload(p, 7, "QUJD");
    char *text = cJSON_PrintUnformatted(p);
    puts(error ? error : text);
    cJSON_free(text);
    cJSON_Delete(p);
    return 0;
}
"""
        size = {"width": 640, "height": 480}
        with tempfile.TemporaryDirectory(prefix="camera-payload-") as name:
            source, exe = Path(name) / "payload.c", Path(name) / "run"
            source.write_text(program)
            link_fakes = ROOT / "tests/link_fakes"
            r = subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                                *sanitizer_flags(), "-I", str(link_fakes),
                                "-I", str(ROOT / "main"), str(source), str(link_fakes / "cJSON.c"), "-o", str(exe)],
                               text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            def answer(saved, size_bytes, proof):
                run = subprocess.run([str(exe), str(saved), str(size_bytes), str(proof)], text=True,
                                     capture_output=True, timeout=30)
                self.assertEqual(run.returncode, 0, run.stderr)
                return run.stdout.strip()

            self.assertEqual(json.loads(answer(1, 90000, 1)),
                             {"format": "jpeg", "path": "workspace/devices/camera/a.jpg", **size, "bytes": 90000})
            self.assertEqual(json.loads(answer(0, 90000, 1)),
                             {"format": "jpeg-base64", **size, "bytes": 90000, "data_base64": "QUJD",
                              "note": "not saved to your files (no device session); sent inline"})
            self.assertIn("token proof", answer(0, 9000, 0))


if __name__ == "__main__":
    unittest.main()
