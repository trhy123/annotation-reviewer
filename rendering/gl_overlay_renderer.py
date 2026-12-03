from __future__ import annotations

import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterable

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QOpenGLContext,
    QPainter,
    QVector2D,
    QVector4D,
)
from PySide6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
    QOpenGLVertexArrayObject,
)

from rendering.overlay_data_store import (
    CLASS_HORNET,
    FLAG_FIRST,
    FLAG_LAST,
    FLAG_MATCHED,
    FLAG_MERGE_FINAL,
    FLAG_MERGE_ORIGINAL,
    FLAG_PREVIEW_DIM,
    FrameOverlayPacket,
    TextInstance,
)


GL_ACTIVE_TEXTURE = 0x84E0
GL_ARRAY_BUFFER = 0x8892
GL_ARRAY_BUFFER_BINDING = 0x8894
GL_BLEND = 0x0BE2
GL_BLEND_DST_ALPHA = 0x80CA
GL_BLEND_DST_RGB = 0x80C8
GL_BLEND_EQUATION_ALPHA = 0x883D
GL_BLEND_EQUATION_RGB = 0x8009
GL_BLEND_SRC_ALPHA = 0x80CB
GL_BLEND_SRC_RGB = 0x80C9
GL_COLOR_WRITEMASK = 0x0C23
GL_CURRENT_PROGRAM = 0x8B8D
GL_DEPTH_TEST = 0x0B71
GL_ELEMENT_ARRAY_BUFFER = 0x8893
GL_ELEMENT_ARRAY_BUFFER_BINDING = 0x8895
GL_FLOAT = 0x1406
GL_FRAMEBUFFER = 0x8D40
GL_FRAMEBUFFER_BINDING = 0x8CA6
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_ONE = 1
GL_PACK_ALIGNMENT = 0x0D05
GL_PACK_ROW_LENGTH = 0x0D02
GL_PACK_SKIP_PIXELS = 0x0D04
GL_PACK_SKIP_ROWS = 0x0D03
GL_PIXEL_PACK_BUFFER = 0x88EB
GL_PIXEL_PACK_BUFFER_BINDING = 0x88ED
GL_PIXEL_UNPACK_BUFFER = 0x88EC
GL_PIXEL_UNPACK_BUFFER_BINDING = 0x88EF
GL_SCISSOR_TEST = 0x0C11
GL_SRC_ALPHA = 0x0302
GL_TEXTURE0 = 0x84C0
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE_BINDING_2D = 0x8069
GL_TRIANGLES = 0x0004
GL_UNPACK_ALIGNMENT = 0x0CF5
GL_UNPACK_ROW_LENGTH = 0x0CF2
GL_UNPACK_SKIP_PIXELS = 0x0CF4
GL_UNPACK_SKIP_ROWS = 0x0CF3
GL_VERTEX_ARRAY_BINDING = 0x85B5
GL_VIEWPORT = 0x0BA2


INSTANCE_GEOMETRY_VERTEX = """
attribute highp vec2 a_unit;
attribute highp vec4 i_rect;
attribute lowp vec4 i_color;
attribute lowp vec4 i_diagonal_color;
attribute lowp vec4 i_fill_color;
attribute highp vec4 i_params;
uniform highp vec2 u_image_size;
uniform highp vec2 u_output_size;
uniform highp vec4 u_draw_rect;
uniform highp vec2 u_viewport;
uniform highp float u_pixel_scale;
uniform highp vec3 u_source_to_output_0;
uniform highp vec3 u_source_to_output_1;
uniform highp vec3 u_source_to_output_2;
varying highp vec2 v_source;
varying highp vec4 v_rect;
varying lowp vec4 v_color;
varying lowp vec4 v_diagonal_color;
varying lowp vec4 v_fill_color;
varying highp vec4 v_params;
varying highp vec2 v_marker_p;
varying highp vec2 v_marker_size;
void main() {
    highp vec2 source_per_widget = u_image_size / max(abs(u_draw_rect.zw), vec2(0.0001));
    highp vec2 padding = source_per_widget * ((max(i_params.x, 1.0) + 3.0) * u_pixel_scale);
    highp vec2 source = mix(i_rect.xy - padding, i_rect.zw + padding, a_unit);
    highp vec3 source_point = vec3(source, 1.0);
    highp float denominator = dot(u_source_to_output_2, source_point);
    highp vec2 output_point = vec2(
        dot(u_source_to_output_0, source_point),
        dot(u_source_to_output_1, source_point)
    ) / max(abs(denominator), 0.000001) * sign(denominator);
    highp vec2 widget = u_draw_rect.xy + (output_point / u_output_size) * u_draw_rect.zw;
    v_marker_p = vec2(0.0);
    v_marker_size = vec2(0.0);
    if (i_params.z >= 1.5) {
        highp vec2 center_source = (i_rect.xy + i_rect.zw) * 0.5;
        highp vec3 center_point = vec3(center_source, 1.0);
        highp float center_denominator = dot(u_source_to_output_2, center_point);
        highp vec2 center_output = vec2(
            dot(u_source_to_output_0, center_point),
            dot(u_source_to_output_1, center_point)
        ) / max(abs(center_denominator), 0.000001) * sign(center_denominator);
        highp vec2 center_widget =
            u_draw_rect.xy + (center_output / u_output_size) * u_draw_rect.zw;
        highp vec2 marker_size =
            max(i_rect.zw - i_rect.xy, vec2(1.0)) * u_pixel_scale;
        highp vec2 marker_padding =
            vec2((max(i_params.x, 1.0) + 4.0) * u_pixel_scale);
        highp vec2 marker_quad_size = marker_size + marker_padding * 2.0;
        widget = center_widget + (a_unit - vec2(0.5)) * marker_quad_size;
        v_marker_p = a_unit * marker_quad_size - marker_padding;
        v_marker_size = marker_size;
    }
    highp vec2 clip = vec2(widget.x / u_viewport.x * 2.0 - 1.0,
                           1.0 - widget.y / u_viewport.y * 2.0);
    gl_Position = vec4(clip, 0.0, 1.0);
    v_source = source;
    v_rect = i_rect;
    v_color = i_color;
    v_diagonal_color = i_diagonal_color;
    v_fill_color = i_fill_color;
    v_params = i_params;
}
"""

INSTANCE_GEOMETRY_FRAGMENT = """
uniform highp vec2 u_image_size;
uniform highp vec4 u_draw_rect;
uniform highp float u_pixel_scale;
varying highp vec2 v_source;
varying highp vec4 v_rect;
varying lowp vec4 v_color;
varying lowp vec4 v_diagonal_color;
varying lowp vec4 v_fill_color;
varying highp vec4 v_params;
varying highp vec2 v_marker_p;
varying highp vec2 v_marker_size;

highp float flag(highp float value, highp float bit) {
    return mod(floor(value / bit), 2.0);
}

highp float segment_distance(highp vec2 p, highp vec2 a, highp vec2 b) {
    highp vec2 ab = b - a;
    highp float denom = max(dot(ab, ab), 0.0001);
    highp float t = clamp(dot(p - a, ab) / denom, 0.0, 1.0);
    return length(p - (a + t * ab));
}

void main() {
    highp vec2 scale = abs(u_draw_rect.zw / u_image_size);
    highp vec2 size_px = max((v_rect.zw - v_rect.xy) * scale, vec2(0.0001));
    highp vec2 p = (v_source - v_rect.xy) * scale;
    highp float width = max(v_params.x, 1.0) * u_pixel_scale;
    highp float flags = v_params.y;
    highp float marker = v_params.z;
    highp float selected_alpha = v_params.w;
    highp float selected = flag(flags, 128.0);
    highp float matched = max(flag(flags, 16.0), flag(flags, 64.0));
    highp float merge_final = flag(flags, 64.0);
    highp float diagonal_width = width;
    if (marker >= 1.5) {
        size_px = max(v_marker_size, vec2(0.0001));
        p = v_marker_p;
    }
    highp float inside_rect = (
        p.x >= 0.0 && p.y >= 0.0
        && p.x <= size_px.x && p.y <= size_px.y
    ) ? 1.0 : 0.0;
    lowp vec4 output_color = vec4(0.0);

    if (selected > 0.5 && inside_rect > 0.5 && marker < 1.5) {
        output_color = vec4(v_color.rgb, selected_alpha);
    }

    if (marker < 1.5) {
        // Center the unchanged stroke width on the boundary. Clipping its
        // outer half made one-pixel edges disappear at fractional zooms.
        highp vec2 q = abs(p - size_px * 0.5) - size_px * 0.5;
        highp float edge = abs(max(q.x, q.y));
        highp float coverage = clamp(width * 0.5 + 0.5 - edge, 0.0, 1.0);
        if (marker > 0.5 && coverage > 0.0) {
            output_color = vec4(v_color.rgb, max(output_color.a, v_color.a * coverage));
        }
        if (matched > 0.5) {
            highp float diagonal = min(
                segment_distance(p, vec2(0.0), size_px),
                segment_distance(p, vec2(0.0, size_px.y), vec2(size_px.x, 0.0))
            );
            if (diagonal <= diagonal_width * 0.5) {
                output_color = v_diagonal_color;
            }
        }
    } else {
        highp vec2 center = size_px * 0.5;
        highp float radius = max(1.0, min(size_px.x, size_px.y) * 0.5);
        if (marker < 2.5) {
            highp float center_distance = length(p - center);
            if (center_distance <= radius && v_fill_color.a > 0.0) {
                output_color = v_fill_color;
            }
            highp float circle_edge = abs(length(p - center) - radius);
            if (circle_edge <= width * 0.5) {
                output_color = v_color;
            }
            if (selected > 0.5 && center_distance <= radius) {
                output_color = vec4(v_color.rgb, selected_alpha);
            }
        }
        if (marker > 2.5 && selected > 0.5) {
            highp float ring = abs(length(p - center) - (radius + 2.5 * u_pixel_scale));
            if (ring <= 3.0 * u_pixel_scale) {
                output_color = vec4(0.0, 0.0, 0.0, 1.0);
            }
            if (ring <= 1.5 * u_pixel_scale) {
                output_color = vec4(1.0);
            }
        }
        if (marker > 3.5 && marker < 4.5) {
            highp vec2 delta = abs(p - center);
            highp float plus_distance = min(delta.x, delta.y);
            highp float arm = max(delta.x, delta.y);
            if (arm <= radius && plus_distance <= 3.0 * u_pixel_scale) {
                output_color = vec4(0.0, 0.0, 0.0, 1.0);
            }
            if (arm <= radius && plus_distance <= 2.0 * u_pixel_scale) {
                output_color = vec4(1.0);
            }
            if (arm <= radius && plus_distance <= 0.9 * u_pixel_scale) {
                output_color = v_color;
            }
        }
        if (marker > 4.5 && marker < 5.5) {
            highp float diagonal = min(
                segment_distance(p, vec2(0.0), size_px),
                segment_distance(p, vec2(0.0, size_px.y), vec2(size_px.x, 0.0))
            );
            if (diagonal <= 3.0 * u_pixel_scale) {
                output_color = vec4(0.0, 0.0, 0.0, 1.0);
            }
            if (diagonal <= 1.8 * u_pixel_scale) {
                output_color = vec4(1.0);
            }
            if (diagonal <= 0.8 * u_pixel_scale) {
                output_color = v_color;
            }
        }
        if (marker > 5.5) {
            highp vec2 top = vec2(center.x, 0.0);
            highp vec2 left = vec2(0.0, size_px.y);
            highp vec2 right = size_px;
            highp float normalized_y = p.y / max(size_px.y, 0.0001);
            highp float half_width = normalized_y * center.x;
            highp float inside_triangle = (
                p.y >= 0.0 && p.y <= size_px.y
                && abs(p.x - center.x) <= half_width
            ) ? 1.0 : 0.0;
            if (inside_triangle > 0.5) {
                output_color = v_color;
                highp float triangle_edge = min(
                    segment_distance(p, top, left),
                    min(
                        segment_distance(p, top, right),
                        segment_distance(p, left, right)
                    )
                );
                if (triangle_edge <= 1.5 * u_pixel_scale) {
                    output_color = vec4(0.0, 0.0, 0.0, 1.0);
                }
            }
        }
        if (matched > 0.5 && marker < 3.5) {
            highp float diagonal = min(
                segment_distance(p, vec2(0.0), size_px),
                segment_distance(p, vec2(0.0, size_px.y), vec2(size_px.x, 0.0))
            );
            if (diagonal <= diagonal_width * 0.5) {
                output_color = v_diagonal_color;
            }
        }
    }
    if (output_color.a <= 0.0) {
        discard;
    }
    if (flag(flags, 2048.0) > 0.5) {
        output_color.a *= 0.3;
    }
    gl_FragColor = output_color;
}
"""

TRAIL_VERTEX = """
attribute highp vec2 a_unit;
attribute highp vec4 i_segment;
attribute lowp vec4 i_color;
attribute highp vec3 i_params;
attribute highp float i_offset;
uniform highp vec2 u_image_size;
uniform highp vec2 u_output_size;
uniform highp vec4 u_draw_rect;
uniform highp vec2 u_viewport;
uniform highp float u_pixel_scale;
uniform highp vec3 u_source_to_output_0;
uniform highp vec3 u_source_to_output_1;
uniform highp vec3 u_source_to_output_2;
varying lowp vec4 v_color;
varying highp float v_along;
varying highp float v_style;
varying highp float v_across;
varying highp float v_half_width;
varying highp float v_wave_amp;
void main() {
    highp vec2 left;
    highp vec2 right;
    if (i_params.z > 0.5) {
        left = i_segment.xy;
        right = i_segment.zw;
    } else {
        highp vec3 source_left = vec3(i_segment.xy, 1.0);
        highp vec3 source_right = vec3(i_segment.zw, 1.0);
        highp float left_denominator = dot(u_source_to_output_2, source_left);
        highp float right_denominator = dot(u_source_to_output_2, source_right);
        highp vec2 left_output = vec2(
            dot(u_source_to_output_0, source_left),
            dot(u_source_to_output_1, source_left)
        ) / max(abs(left_denominator), 0.000001) * sign(left_denominator);
        highp vec2 right_output = vec2(
            dot(u_source_to_output_0, source_right),
            dot(u_source_to_output_1, source_right)
        ) / max(abs(right_denominator), 0.000001) * sign(right_denominator);
        left = u_draw_rect.xy + (left_output / u_output_size) * u_draw_rect.zw;
        right = u_draw_rect.xy + (right_output / u_output_size) * u_draw_rect.zw;
    }
    highp vec2 vector = right - left;
    highp float length_px = max(length(vector), 0.0001);
    highp vec2 normal = vec2(-vector.y, vector.x) / length_px;
    highp float half_width = max(i_params.x,1.0) * u_pixel_scale * 0.5;
    highp float wave_amp = i_params.y > 3.5 ? max(2.0,i_params.x*2.0)*u_pixel_scale : 0.0;
    highp vec2 widget = mix(left, right, a_unit.x)
        + normal * (a_unit.y * 2.0 - 1.0) * (half_width+wave_amp);
    highp vec2 clip = vec2(widget.x / u_viewport.x * 2.0 - 1.0,
                           1.0 - widget.y / u_viewport.y * 2.0);
    gl_Position = vec4(clip, 0.0, 1.0);
    v_color = i_color;
    v_along = (a_unit.x + i_offset / max(length(i_segment.zw-i_segment.xy), 0.0001)) * length_px;
    v_style = i_params.y;
    v_across = (a_unit.y*2.0-1.0)*(half_width+wave_amp);
    v_half_width = half_width;
    v_wave_amp = wave_amp;
}
"""

TRAIL_FRAGMENT = """
varying lowp vec4 v_color;
varying highp float v_along;
varying highp float v_style;
varying highp float v_across;
varying highp float v_half_width;
varying highp float v_wave_amp;
void main() {
    if (v_style > 0.5 && v_style < 1.5 && mod(v_along, 14.0) > 8.0) {
        discard;
    }
    if (v_style > 1.5 && v_style < 2.5 && mod(v_along, 7.0) > 2.5) {
        discard;
    }
    if (v_style > 2.5 && v_style < 3.5) {
        highp float phase = mod(v_along, 20.0);
        if (phase > 8.0 && (phase < 13.0 || phase > 15.5)) {
            discard;
        }
    }
    if (v_style > 3.5 && abs(v_across-sin(v_along*0.7853981634)*v_wave_amp) > v_half_width) {
        discard;
    }
    gl_FragColor = v_color;
}
"""

# Temporal gradients reuse the ordinary line extrusion and Camera transform.
TEMPORAL_TRAIL_VERTEX = TRAIL_VERTEX.replace(
    "attribute lowp vec4 i_color;\nattribute highp vec3 i_params;",
    """attribute highp vec2 i_frames;
uniform highp vec4 u_near;
uniform highp vec4 u_far;
uniform highp vec4 u_time;
uniform highp vec4 u_trail;
uniform highp float u_after;""").replace("void main() {", """void main() {
    highp float near_frame = u_after > 0.5 ? min(i_frames.x, i_frames.y) : max(i_frames.x, i_frames.y);
    highp float age = u_after > 0.5 ? near_frame-u_time.x : u_time.x-near_frame;
    highp float denominator = max(1.0, u_after > 0.5 ? u_time.z-u_time.x : u_time.x-u_time.y);
    highp float ratio = u_trail.w > 0.5 ? 0.0 : clamp(age/denominator, 0.0, 1.0);
    lowp vec4 i_color = floor(mix(u_near, u_far, ratio)+0.5)/255.0;
    highp vec3 i_params = vec3(mix(u_trail.x, u_trail.y, ratio), u_trail.z, 0.0);
    if (i_params.x <= 0.0 || (u_trail.w < 0.5 && (age < 0.0 || (u_time.w > 0.0 && age > u_time.w)))) {
        gl_Position = vec4(2.0,2.0,0.0,1.0);
        v_color=vec4(0.0);v_style=0.0;v_along=0.0;
        return;
    }
""")

TEXT_VERTEX = """
attribute highp vec2 a_unit;
attribute highp vec2 i_anchor;
attribute highp vec4 i_offset_rect;
attribute highp vec4 i_uv_rect;
attribute lowp vec4 i_color;
attribute lowp vec4 i_outline_color;
attribute highp float i_outline_width;
attribute highp float i_screen_space;
uniform highp vec2 u_image_size;
uniform highp vec2 u_output_size;
uniform highp vec4 u_draw_rect;
uniform highp vec2 u_viewport;
uniform highp float u_pixel_scale;
uniform highp vec3 u_source_to_output_0;
uniform highp vec3 u_source_to_output_1;
uniform highp vec3 u_source_to_output_2;
varying highp vec2 v_uv;
varying lowp vec4 v_color;
varying lowp vec4 v_outline_color;
varying highp float v_outline_width;
void main() {
    highp vec2 offset = mix(i_offset_rect.xy, i_offset_rect.zw, a_unit) * u_pixel_scale;
    highp vec2 widget;
    if (i_screen_space > 0.5) {
        widget = i_anchor + offset;
    } else {
        highp vec3 source_anchor = vec3(i_anchor, 1.0);
        highp float denominator = dot(u_source_to_output_2, source_anchor);
        highp vec2 output_anchor = vec2(
            dot(u_source_to_output_0, source_anchor),
            dot(u_source_to_output_1, source_anchor)
        ) / max(abs(denominator), 0.000001) * sign(denominator);
        widget = u_draw_rect.xy + (output_anchor / u_output_size) * u_draw_rect.zw + offset;
    }
    highp vec2 clip = vec2(widget.x / u_viewport.x * 2.0 - 1.0,
                           1.0 - widget.y / u_viewport.y * 2.0);
    gl_Position = vec4(clip, 0.0, 1.0);
    v_uv = mix(i_uv_rect.xy, i_uv_rect.zw, a_unit);
    v_color = i_color;
    v_outline_color = i_outline_color;
    v_outline_width = i_outline_width;
}
"""

TEXT_FRAGMENT = """
uniform sampler2D u_atlas;
uniform highp vec2 u_atlas_texel;
varying highp vec2 v_uv;
varying lowp vec4 v_color;
varying lowp vec4 v_outline_color;
varying highp float v_outline_width;
void main() {
    lowp float body = texture2D(u_atlas, v_uv).a;
    highp vec2 step_uv = u_atlas_texel * max(v_outline_width, 0.0);
    lowp float around = 0.0;
    if (v_outline_width > 0.0) {
        around = max(around, texture2D(u_atlas, v_uv + vec2(step_uv.x, 0.0)).a);
        around = max(around, texture2D(u_atlas, v_uv - vec2(step_uv.x, 0.0)).a);
        around = max(around, texture2D(u_atlas, v_uv + vec2(0.0, step_uv.y)).a);
        around = max(around, texture2D(u_atlas, v_uv - vec2(0.0, step_uv.y)).a);
        around = max(around, texture2D(u_atlas, v_uv + step_uv).a);
        around = max(around, texture2D(u_atlas, v_uv - step_uv).a);
        around = max(around, texture2D(u_atlas, v_uv + vec2(step_uv.x, -step_uv.y)).a);
        around = max(around, texture2D(u_atlas, v_uv + vec2(-step_uv.x, step_uv.y)).a);
    }
    lowp float outline_alpha = max(around - body, 0.0) * v_outline_color.a;
    lowp float body_alpha = body * v_color.a;
    lowp float alpha = max(body_alpha, outline_alpha);
    if (alpha <= 0.001) {
        discard;
    }
    lowp vec3 rgb = mix(v_outline_color.rgb, v_color.rgb, clamp(body_alpha / alpha, 0.0, 1.0));
    gl_FragColor = vec4(rgb, alpha);
}
"""


@dataclass(frozen=True, slots=True)
class RenderMetrics:
    upload_bytes: int = 0
    upload_ms: float = 0.0
    geometry_ms: float = 0.0
    text_ms: float = 0.0
    draw_calls: int = 0
    geometry_instances: int = 0
    trail_instances: int = 0
    text_glyphs: int = 0


def axis_label_offset(text, size, tick_length, *, horizontal, device=None, pixel_font=False, outline_width=0):
    """Return a baseline offset from a tick, keeping a small visible gap."""
    font = QFont()
    if pixel_font:
        font.setPixelSize(max(6, int(round(float(size) * 1.333333))))
    else:
        font.setPointSizeF(max(1.0, float(size)))
    font.setWeight(QFont.Weight.Medium)
    metrics = QFontMetricsF(font, device)
    bounds = metrics.tightBoundingRect(text)
    if bounds.left() >= 99999 or bounds.top() >= 99999:
        bounds = QRectF(0, -metrics.ascent(), metrics.horizontalAdvance(text), metrics.height())
    edge = float(tick_length) + 3.0 + max(0.0, float(outline_width))
    if horizontal:
        return -bounds.center().x(), edge - bounds.top()
    return edge - bounds.left(), -bounds.center().y()


@dataclass(frozen=True, slots=True)
class Glyph:
    uv: tuple[float, float, float, float]
    width: float
    height: float
    advance: float
    bearing_x: float
    bearing_y: float


class GlyphAtlas:
    def __init__(self, size: int = 2048):
        self.size = max(512, int(size))
        self.texture: QOpenGLTexture | None = None
        self.glyphs: dict[tuple[str, int, int, bool], Glyph] = {}
        self._requested: set[tuple[str, int, int, bool]] = set()
        self._dirty = True
        self.text_runs = OrderedDict()

    def ensure(self, text: Iterable[TextInstance]) -> None:
        for instance in text:
            pixel_size = max(6, int(round(float(instance.size) * 1.333333)))
            runs = instance.runs or ((instance.text, instance.weight, instance.italic),)
            for text_part, weight, italic in runs:
                for char in text_part:
                    key = (char, pixel_size, max(100, min(900, int(weight))), italic)
                    if key not in self._requested:
                        self._requested.add(key)
                        self._dirty = True
        if self._dirty:
            self._rebuild()

    def glyph(self, char: str, size: float, weight: int, italic: bool = False) -> Glyph | None:
        key = (
            char,
            max(6, int(round(float(size) * 1.333333))),
            max(100, min(900, int(weight))),
            italic,
        )
        return self.glyphs.get(key)

    def bind(self) -> bool:
        if self.texture is None:
            return False
        self.texture.bind(0)
        return True

    def release(self) -> None:
        if self.texture is not None:
            self.texture.release()

    def destroy(self) -> None:
        if self.texture is not None:
            self.texture.destroy()
            self.texture = None

    def _rebuild(self) -> None:
        if QOpenGLContext.currentContext() is None:
            raise RuntimeError("Glyph atlas rebuild requires a current OpenGL context.")
        image = QImage(self.size, self.size, QImage.Format.Format_RGBA8888)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        x = 4
        y = 4
        row_height = 0
        glyphs: dict[tuple[str, int, int, bool], Glyph] = {}
        try:
            for char, pixel_size, weight, italic in sorted(
                self._requested,
                key=lambda item: (item[1], item[2], item[0]),
            ):
                font = QFont()
                font.setPixelSize(pixel_size)
                font.setItalic(italic)
                try:
                    font.setWeight(QFont.Weight(weight))
                except Exception:
                    font.setBold(weight >= 600)
                metrics = QFontMetricsF(font)
                bounds = metrics.boundingRect(char)
                padding = 4
                width = max(2, int(math.ceil(bounds.width())) + 2 * padding)
                height = max(2, int(math.ceil(metrics.height())) + 2 * padding)
                if x + width >= self.size:
                    x = 4
                    y += row_height + 2
                    row_height = 0
                if y + height >= self.size:
                    raise RuntimeError(
                        f"GPU glyph atlas is full ({self.size}x{self.size}); "
                        "reduce font variants or disable GPU text sprites."
                    )
                painter.setFont(font)
                painter.setPen(QColor(255, 255, 255, 255))
                baseline = y + padding + metrics.ascent()
                painter.drawText(QPointF(float(x + padding), float(baseline)), char)
                glyphs[(char, pixel_size, weight, italic)] = Glyph(
                    uv=(
                        float(x) / self.size,
                        float(y) / self.size,
                        float(x + width) / self.size,
                        float(y + height) / self.size,
                    ),
                    width=float(width),
                    height=float(height),
                    advance=float(metrics.horizontalAdvance(char)),
                    bearing_x=float(bounds.left()) - padding,
                    bearing_y=float(metrics.ascent()) + padding,
                )
                x += width + 2
                row_height = max(row_height, height)
        finally:
            painter.end()
        self.glyphs = glyphs
        self.text_runs.clear()
        if self.texture is not None:
            self.texture.destroy()
        self.texture = QOpenGLTexture(image)
        self.texture.setMinMagFilters(
            QOpenGLTexture.Filter.Linear,
            QOpenGLTexture.Filter.Linear,
        )
        self.texture.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        self._dirty = False


class GlStateGuard:
    """Capture and exactly restore state shared with libmpv and QPainter."""

    def __init__(
        self,
        gl: Any,
        *,
        viewport: tuple[int, int, int, int],
    ):
        self.gl = gl
        self.framebuffer = self._scalar(gl.glGetIntegerv(GL_FRAMEBUFFER_BINDING))
        self.array_buffer = self._scalar(gl.glGetIntegerv(GL_ARRAY_BUFFER_BINDING))
        self.element_buffer = self._scalar(gl.glGetIntegerv(GL_ELEMENT_ARRAY_BUFFER_BINDING))
        self.pixel_pack = self._scalar(gl.glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING))
        self.pixel_unpack = self._scalar(gl.glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING))
        self.vao = self._scalar(gl.glGetIntegerv(GL_VERTEX_ARRAY_BINDING))
        self.program = self._scalar(gl.glGetIntegerv(GL_CURRENT_PROGRAM))
        self.active_texture = self._scalar(gl.glGetIntegerv(GL_ACTIVE_TEXTURE), GL_TEXTURE0)
        self.active_texture_binding = self._scalar(gl.glGetIntegerv(GL_TEXTURE_BINDING_2D))
        gl.glActiveTexture(GL_TEXTURE0)
        self.texture0_binding = self._scalar(gl.glGetIntegerv(GL_TEXTURE_BINDING_2D))
        gl.glActiveTexture(self.active_texture)
        # PySide 6.11's one-argument overloads for multi-value state queries
        # (notably GL_VIEWPORT and GL_COLOR_WRITEMASK) can access-violate on
        # Windows instead of raising a Python exception. The caller already
        # owns the complete target viewport, and both libmpv and QPainter
        # require all color channels enabled at this boundary.
        self.viewport = tuple(int(value) for value in viewport)
        self.blend = bool(gl.glIsEnabled(GL_BLEND))
        self.depth = bool(gl.glIsEnabled(GL_DEPTH_TEST))
        self.scissor = bool(gl.glIsEnabled(GL_SCISSOR_TEST))
        self.blend_src_rgb = self._scalar(gl.glGetIntegerv(GL_BLEND_SRC_RGB), GL_SRC_ALPHA)
        self.blend_dst_rgb = self._scalar(
            gl.glGetIntegerv(GL_BLEND_DST_RGB),
            GL_ONE_MINUS_SRC_ALPHA,
        )
        self.blend_src_alpha = self._scalar(gl.glGetIntegerv(GL_BLEND_SRC_ALPHA), GL_SRC_ALPHA)
        self.blend_dst_alpha = self._scalar(
            gl.glGetIntegerv(GL_BLEND_DST_ALPHA),
            GL_ONE_MINUS_SRC_ALPHA,
        )
        self.blend_eq_rgb = self._scalar(gl.glGetIntegerv(GL_BLEND_EQUATION_RGB))
        self.blend_eq_alpha = self._scalar(gl.glGetIntegerv(GL_BLEND_EQUATION_ALPHA))
        self.color_mask = (True, True, True, True)
        self.pixel_store = {
            key: self._scalar(gl.glGetIntegerv(key), default)
            for key, default in (
                (GL_UNPACK_ALIGNMENT, 4),
                (GL_UNPACK_ROW_LENGTH, 0),
                (GL_UNPACK_SKIP_ROWS, 0),
                (GL_UNPACK_SKIP_PIXELS, 0),
                (GL_PACK_ALIGNMENT, 4),
                (GL_PACK_ROW_LENGTH, 0),
                (GL_PACK_SKIP_ROWS, 0),
                (GL_PACK_SKIP_PIXELS, 0),
            )
        }

    @staticmethod
    def _scalar(value: Any, default: int = 0) -> int:
        try:
            if hasattr(value, "__len__") and not isinstance(value, (str, bytes)):
                return int(value[0])
            return int(value)
        except Exception:
            return int(default)

    @classmethod
    def _tuple(
        cls,
        value: Any,
        count: int,
        default: tuple[int, ...],
    ) -> tuple[int, ...]:
        try:
            return tuple(int(value[index]) for index in range(count))
        except Exception:
            return default

    def restore(self) -> None:
        gl = self.gl
        gl.glBindFramebuffer(GL_FRAMEBUFFER, self.framebuffer)
        gl.glBindVertexArray(self.vao)
        gl.glBindBuffer(GL_ARRAY_BUFFER, self.array_buffer)
        gl.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, self.element_buffer)
        gl.glBindBuffer(GL_PIXEL_PACK_BUFFER, self.pixel_pack)
        gl.glBindBuffer(GL_PIXEL_UNPACK_BUFFER, self.pixel_unpack)
        gl.glUseProgram(self.program)
        gl.glActiveTexture(GL_TEXTURE0)
        gl.glBindTexture(GL_TEXTURE_2D, self.texture0_binding)
        gl.glActiveTexture(self.active_texture)
        gl.glBindTexture(GL_TEXTURE_2D, self.active_texture_binding)
        gl.glViewport(*self.viewport)
        gl.glBlendFuncSeparate(
            self.blend_src_rgb,
            self.blend_dst_rgb,
            self.blend_src_alpha,
            self.blend_dst_alpha,
        )
        gl.glBlendEquationSeparate(self.blend_eq_rgb, self.blend_eq_alpha)
        gl.glColorMask(*self.color_mask)
        for key, value in self.pixel_store.items():
            gl.glPixelStorei(key, value)
        (gl.glEnable if self.blend else gl.glDisable)(GL_BLEND)
        (gl.glEnable if self.depth else gl.glDisable)(GL_DEPTH_TEST)
        (gl.glEnable if self.scissor else gl.glDisable)(GL_SCISSOR_TEST)


def _next_capacity(required: int) -> int:
    required = max(256, int(required))
    return 1 << (required - 1).bit_length()


def _upload_buffer(
    buffer: QOpenGLBuffer,
    values: np.ndarray,
    capacity: int,
) -> tuple[int, int]:
    byte_count = int(values.nbytes)
    if byte_count <= 0:
        return int(capacity), 0
    payload = values.tobytes(order="C")
    buffer.bind()
    try:
        if byte_count > int(capacity):
            capacity = _next_capacity(byte_count)
            try:
                buffer.allocate(int(capacity))
            except TypeError:
                buffer.allocate(None, int(capacity))
        buffer.write(0, payload, byte_count)
    finally:
        buffer.release()
    return int(capacity), byte_count


class GlOverlayRenderer:
    """Retained instanced OpenGL renderer for video-space overlays."""

    _UNIT_QUAD = np.ascontiguousarray(
        (
            (0.0, 0.0),
            (1.0, 0.0),
            (1.0, 1.0),
            (0.0, 0.0),
            (1.0, 1.0),
            (0.0, 1.0),
        ),
        dtype=np.float32,
    )

    def __init__(self):
        self.geometry_program: QOpenGLShaderProgram | None = None
        self.trail_program: QOpenGLShaderProgram | None = None
        self.temporal_program = None
        self.temporal_error = ''
        self.temporal_buffers = OrderedDict()
        self.text_program: QOpenGLShaderProgram | None = None
        self.vao = QOpenGLVertexArrayObject()
        self.quad_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.geometry_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.trail_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self.text_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self._capacities = {"geometry": 0, "trail": 0, "text": 0}
        self.atlas = GlyphAtlas()
        self.packet: FrameOverlayPacket | None = None
        self._packet_key: tuple[int, int, int] | None = None
        self._geometry_instances = np.empty((0, 20), dtype=np.float32)
        self._trail_instances = np.empty((0, 12), dtype=np.float32)
        self._text_instances = np.empty((0, 20), dtype=np.float32)
        self._geometry_dirty = False
        self._trail_dirty = False
        self._text_dirty = False
        self._text_upload_dirty = False
        self.initialized = False
        self.last_error = ""
        self.last_metrics = RenderMetrics()

    def initialize(self) -> None:
        if self.initialized:
            return
        if QOpenGLContext.currentContext() is None:
            raise RuntimeError("No current OpenGL context for overlay initialization.")
        self.geometry_program = self._program(
            INSTANCE_GEOMETRY_VERTEX,
            INSTANCE_GEOMETRY_FRAGMENT,
        )
        self.trail_program = self._program(TRAIL_VERTEX, TRAIL_FRAGMENT)
        self.text_program = self._program(TEXT_VERTEX, TEXT_FRAGMENT)
        if not self.vao.create():
            raise RuntimeError("Could not create retained overlay VAO.")
        for buffer, usage in (
            (self.quad_vbo, QOpenGLBuffer.UsagePattern.StaticDraw),
            (self.geometry_vbo, QOpenGLBuffer.UsagePattern.DynamicDraw),
            (self.trail_vbo, QOpenGLBuffer.UsagePattern.DynamicDraw),
            (self.text_vbo, QOpenGLBuffer.UsagePattern.DynamicDraw),
        ):
            if not buffer.create():
                raise RuntimeError("Could not create retained overlay VBOs.")
            buffer.setUsagePattern(usage)
        self.quad_vbo.bind()
        self.quad_vbo.allocate(self._UNIT_QUAD.tobytes(), int(self._UNIT_QUAD.nbytes))
        self.quad_vbo.release()
        self.initialized = True

    def destroy(self) -> None:
        try:
            for buffer in (self.quad_vbo, self.geometry_vbo, self.trail_vbo, self.text_vbo):
                buffer.destroy()
            for buffer,_capacity,_count in self.temporal_buffers.values():
                buffer.destroy()
            self.temporal_buffers.clear()
            self.temporal_program = None
            self.temporal_error = ''
            self.vao.destroy()
            self.atlas.destroy()
        finally:
            self.geometry_program = None
            self.trail_program = None
            self.text_program = None
            self._capacities = {"geometry": 0, "trail": 0, "text": 0}
            self.initialized = False

    def set_packet(self, packet: FrameOverlayPacket | None) -> None:
        self.packet = packet
        if packet is None:
            self._packet_key = None
            self._geometry_instances = np.empty((0, 20), dtype=np.float32)
            self._trail_instances = np.empty((0, 12), dtype=np.float32)
            self._text_instances = np.empty((0, 20), dtype=np.float32)
            self._geometry_dirty = True
            self._trail_dirty = True
            self._text_dirty = False
            self._text_upload_dirty = True
            return
        key = (int(packet.revision), int(packet.frame_id), int(packet.generation))
        if key == self._packet_key:
            return
        self._packet_key = key
        self._geometry_instances = build_geometry_instances(packet)
        self._trail_instances = build_trail_instances(packet)
        self._geometry_dirty = True
        self._trail_dirty = True
        self._text_dirty = True

    def render(
        self,
        *,
        draw_rect: tuple[float, float, float, float],
        viewport: tuple[int, int],
        framebuffer: int,
        source_to_output: np.ndarray | None = None,
        output_size: tuple[int, int] | None = None,
        pixel_ratio: float = 1.0,
        draw_geometry: bool = True,
        draw_trails: bool = True,
        draw_text: bool = True,
        collect_metrics: bool = True,
    ) -> RenderMetrics | None:
        if self.packet is None:
            return RenderMetrics() if collect_metrics else None
        self.initialize()
        temporal = self.packet.shader_trails
        if temporal and self.temporal_program is None and not self.temporal_error:
            try:
                self.temporal_program = self._program(TEMPORAL_TRAIL_VERTEX, TRAIL_FRAGMENT)
            except Exception as exc:
                self.temporal_error = str(exc)
        if temporal and self.temporal_error:
            parts = [build_trail_instances(self.packet)] + [batch.cpu_instances(self.packet.frame_id) for batch in temporal]
            self._trail_instances = np.concatenate(parts)
            self._trail_dirty = True
        context = QOpenGLContext.currentContext()
        if context is None:
            raise RuntimeError("OpenGL overlay render called without a current context.")
        gl = context.extraFunctions()
        guard = GlStateGuard(
            gl,
            viewport=(0, 0, max(1, int(viewport[0])), max(1, int(viewport[1]))),
        )
        if self._text_dirty:
            self.atlas.ensure(self.packet.text)
            self._text_instances = build_text_instances(self.packet.text, self.atlas)
            self._text_dirty = False
            self._text_upload_dirty = True

        upload_start = time.perf_counter() if collect_metrics else 0.0
        upload_bytes = 0
        if self._geometry_dirty:
            self._capacities["geometry"], count = _upload_buffer(
                self.geometry_vbo,
                self._geometry_instances,
                self._capacities["geometry"],
            )
            upload_bytes += count
            self._geometry_dirty = False
        if self._trail_dirty:
            self._capacities["trail"], count = _upload_buffer(
                self.trail_vbo,
                self._trail_instances,
                self._capacities["trail"],
            )
            upload_bytes += count
            self._trail_dirty = False
        if self._text_upload_dirty:
            self._capacities["text"], count = _upload_buffer(
                self.text_vbo,
                self._text_instances,
                self._capacities["text"],
            )
            upload_bytes += count
            self._text_upload_dirty = False
        upload_ms = (
            (time.perf_counter() - upload_start) * 1000.0
            if collect_metrics
            else 0.0
        )

        draw_calls = 0
        geometry_ms = 0.0
        text_ms = 0.0
        try:
            gl.glBindFramebuffer(GL_FRAMEBUFFER, int(framebuffer))
            gl.glViewport(0, 0, max(1, int(viewport[0])), max(1, int(viewport[1])))
            gl.glDisable(GL_DEPTH_TEST)
            gl.glDisable(GL_SCISSOR_TEST)
            gl.glColorMask(True, True, True, True)
            gl.glEnable(GL_BLEND)
            gl.glBlendFuncSeparate(
                GL_SRC_ALPHA,
                GL_ONE_MINUS_SRC_ALPHA,
                GL_ONE,
                GL_ONE_MINUS_SRC_ALPHA,
            )
            self.vao.bind()

            started = time.perf_counter() if collect_metrics else 0.0
            if (
                draw_geometry
                and self.geometry_program is not None
                and len(self._geometry_instances)
            ):
                self._draw_instances(
                    gl,
                    self.geometry_program,
                    self.geometry_vbo,
                    (
                        ("i_rect", 0, 4),
                        ("i_color", 4, 4),
                        ("i_diagonal_color", 8, 4),
                        ("i_fill_color", 12, 4),
                        ("i_params", 16, 4),
                    ),
                    stride_floats=20,
                    instance_count=len(self._geometry_instances),
                    draw_rect=draw_rect,
                    viewport=viewport,
                    source_to_output=source_to_output,
                    output_size=output_size,
                    pixel_ratio=pixel_ratio,
                )
                draw_calls += 1
            if (
                draw_trails
                and self.trail_program is not None
                and len(self._trail_instances)
            ):
                self._draw_instances(
                    gl,
                    self.trail_program,
                    self.trail_vbo,
                    (
                        ("i_segment", 0, 4),
                        ("i_color", 4, 4),
                        ("i_params", 8, 3),
                        ("i_offset", 11, 1),
                    ),
                    stride_floats=12,
                    instance_count=len(self._trail_instances),
                    draw_rect=draw_rect,
                    viewport=viewport,
                    source_to_output=source_to_output,
                    output_size=output_size,
                    pixel_ratio=pixel_ratio,
                )
                draw_calls += 1
            if draw_trails and temporal and self.temporal_program is not None:
                trail_matrix = self.packet.shader_trail_to_source
                if trail_matrix is None:
                    trail_matrix = source_to_output
                elif source_to_output is not None:
                    trail_matrix = source_to_output @ trail_matrix
                for batch in temporal:
                    if not batch.visible(self.packet.frame_id):
                        continue
                    entry = self.temporal_buffers.pop(batch.key, None)
                    if entry is None:
                        buffer = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
                        if not buffer.create():
                            raise RuntimeError('Could not allocate temporal trail buffer')
                        buffer.setUsagePattern(QOpenGLBuffer.UsagePattern.StaticDraw)
                        capacity, count = _upload_buffer(buffer, batch.vertices, 0)
                        entry = (buffer, capacity, len(batch.vertices))
                        upload_bytes += count
                    self.temporal_buffers[batch.key] = entry
                    self._draw_instances(gl, self.temporal_program, entry[0],
                        (('i_segment',0,4),('i_frames',4,2),('i_offset',6,1)),stride_floats=7,instance_count=entry[2],
                        draw_rect=draw_rect,viewport=viewport,source_to_output=trail_matrix,
                        output_size=output_size,pixel_ratio=pixel_ratio,
                        temporal_uniforms=batch.uniforms(self.packet.frame_id))
                    draw_calls += 1
            # Old dirty blocks must not accumulate during a long session.
            active = {batch.key for batch in temporal}
            for key in list(self.temporal_buffers):
                if key not in active:
                    self.temporal_buffers.pop(key)[0].destroy()
            if collect_metrics:
                geometry_ms = (time.perf_counter() - started) * 1000.0

            if (
                draw_text
                and self.text_program is not None
                and len(self._text_instances)
            ):
                started = time.perf_counter() if collect_metrics else 0.0
                gl.glActiveTexture(GL_TEXTURE0)
                if not self.atlas.bind():
                    raise RuntimeError("GPU glyph atlas texture is unavailable.")
                self._draw_instances(
                    gl,
                    self.text_program,
                    self.text_vbo,
                    (
                        ("i_anchor", 0, 2),
                        ("i_offset_rect", 2, 4),
                        ("i_uv_rect", 6, 4),
                        ("i_color", 10, 4),
                        ("i_outline_color", 14, 4),
                        ("i_outline_width", 18, 1),
                        ("i_screen_space", 19, 1),
                    ),
                    stride_floats=20,
                    instance_count=len(self._text_instances),
                    draw_rect=draw_rect,
                    viewport=viewport,
                    source_to_output=source_to_output,
                    output_size=output_size,
                    pixel_ratio=pixel_ratio,
                    texture_program=True,
                )
                self.atlas.release()
                draw_calls += 1
                if collect_metrics:
                    text_ms = (time.perf_counter() - started) * 1000.0
        finally:
            try:
                self.vao.release()
            except Exception:
                pass
            guard.restore()

        if not collect_metrics:
            return None
        self.last_metrics = RenderMetrics(
            upload_bytes=int(upload_bytes),
            upload_ms=max(0.0, float(upload_ms)),
            geometry_ms=max(0.0, float(geometry_ms)),
            text_ms=max(0.0, float(text_ms)),
            draw_calls=int(draw_calls),
            geometry_instances=int(len(self._geometry_instances)),
            trail_instances=int(len(self._trail_instances)+sum(len(batch.vertices) for batch in temporal)),
            text_glyphs=int(len(self._text_instances)),
        )
        return self.last_metrics

    def _draw_instances(
        self,
        gl: Any,
        program: QOpenGLShaderProgram,
        instance_buffer: QOpenGLBuffer,
        attributes: tuple[tuple[str, int, int], ...],
        *,
        stride_floats: int,
        instance_count: int,
        draw_rect: tuple[float, float, float, float],
        viewport: tuple[int, int],
        source_to_output: np.ndarray | None,
        output_size: tuple[int, int] | None,
        pixel_ratio: float,
        texture_program: bool = False,
        temporal_uniforms: dict | None = None,
    ) -> None:
        program.bind()
        self._set_common_uniforms(
            gl,
            program,
            draw_rect,
            viewport,
            source_to_output=source_to_output,
            output_size=output_size,
            pixel_ratio=pixel_ratio,
        )
        if temporal_uniforms:
            for name, value in temporal_uniforms.items():
                location = program.uniformLocation(name)
                if isinstance(value, tuple):
                    gl.glUniform4f(location, *map(float,value))
                else:
                    gl.glUniform1f(location, float(value))
        if texture_program:
            gl.glUniform1i(program.uniformLocation("u_atlas"), 0)
            gl.glUniform2f(
                program.uniformLocation("u_atlas_texel"),
                1.0 / float(self.atlas.size),
                1.0 / float(self.atlas.size),
            )
        unit_location = program.attributeLocation("a_unit")
        if unit_location < 0:
            program.release()
            raise RuntimeError("Overlay shader does not expose a_unit.")
        self.quad_vbo.bind()
        program.enableAttributeArray(unit_location)
        program.setAttributeBuffer(unit_location, GL_FLOAT, 0, 2, 2 * 4)
        gl.glVertexAttribDivisor(unit_location, 0)
        self.quad_vbo.release()

        enabled: list[int] = []
        instance_buffer.bind()
        try:
            for name, offset, size in attributes:
                location = program.attributeLocation(name)
                if location < 0:
                    continue
                program.enableAttributeArray(location)
                program.setAttributeBuffer(
                    location,
                    GL_FLOAT,
                    int(offset) * 4,
                    int(size),
                    int(stride_floats) * 4,
                )
                gl.glVertexAttribDivisor(location, 1)
                enabled.append(location)
            gl.glDrawArraysInstanced(
                GL_TRIANGLES,
                0,
                6,
                max(0, int(instance_count)),
            )
        finally:
            for location in enabled:
                gl.glVertexAttribDivisor(location, 0)
                program.disableAttributeArray(location)
            instance_buffer.release()
            program.disableAttributeArray(unit_location)
            program.release()

    @staticmethod
    def _program(vertex_source: str, fragment_source: str) -> QOpenGLShaderProgram:
        program = QOpenGLShaderProgram()
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vertex_source):
            raise RuntimeError(f"Overlay vertex shader failed: {program.log()}")
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fragment_source):
            raise RuntimeError(f"Overlay fragment shader failed: {program.log()}")
        if not program.link():
            raise RuntimeError(f"Overlay shader link failed: {program.log()}")
        return program

    def _set_common_uniforms(
        self,
        gl: Any,
        program: QOpenGLShaderProgram,
        draw_rect: tuple[float, float, float, float],
        viewport: tuple[int, int],
        *,
        source_to_output: np.ndarray | None,
        output_size: tuple[int, int] | None,
        pixel_ratio: float,
    ) -> None:
        assert self.packet is not None
        image_width = float(self.packet.image_size[0])
        image_height = float(self.packet.image_size[1])
        output_width, output_height = (
            (image_width, image_height)
            if output_size is None
            else (max(1.0, float(output_size[0])), max(1.0, float(output_size[1])))
        )
        if source_to_output is None:
            matrix = np.eye(3, dtype=np.float32)
        else:
            matrix = np.asarray(source_to_output, dtype=np.float32).reshape(3, 3)
            if not np.isfinite(matrix).all():
                raise ValueError("Overlay source-to-output matrix contains non-finite values.")
        gl.glUniform2f(
            program.uniformLocation("u_image_size"),
            image_width,
            image_height,
        )
        gl.glUniform2f(
            program.uniformLocation("u_output_size"),
            output_width,
            output_height,
        )
        gl.glUniform4f(
            program.uniformLocation("u_draw_rect"),
            *(float(value) for value in draw_rect),
        )
        gl.glUniform2f(
            program.uniformLocation("u_viewport"),
            float(viewport[0]),
            float(viewport[1]),
        )
        gl.glUniform1f(
            program.uniformLocation("u_pixel_scale"),
            max(0.1, float(pixel_ratio)),
        )
        for row in range(3):
            gl.glUniform3f(
                program.uniformLocation(f"u_source_to_output_{row}"),
                float(matrix[row, 0]),
                float(matrix[row, 1]),
                float(matrix[row, 2]),
            )


def build_geometry_instances(packet: FrameOverlayPacket) -> np.ndarray:
    auto_count = int(len(packet.rects))
    manual_count = int(len(packet.manual_points))
    packet_flags = np.ascontiguousarray(packet.flags, dtype=np.uint16)
    first_indices = np.flatnonzero((packet_flags & np.uint16(FLAG_FIRST)) != 0)
    last_indices = np.flatnonzero((packet_flags & np.uint16(FLAG_LAST)) != 0)
    extra_count = int(len(first_indices) + len(last_indices))
    result = np.zeros((auto_count + manual_count + extra_count, 20), dtype=np.float32)
    if auto_count:
        rects = np.ascontiguousarray(packet.rects, dtype=np.float32).copy()
        marker = 1.0 if packet.marker_mode == "box" else 2.0 if packet.marker_mode == "point" else 0.0
        if marker == 2.0:
            radius = max(1.0, float(packet.point_size) * 0.5)
            centers = np.ascontiguousarray(packet.centers, dtype=np.float32)
            rects[:, 0:2] = centers - radius
            rects[:, 2:4] = centers + radius
        colors = np.ascontiguousarray(packet.colors, dtype=np.float32) / 255.0
        # The geometry shader dims the entire symbol (fill, selection, border),
        # so undo the packet's border-only alpha before that single application.
        colors[(packet_flags & np.uint16(FLAG_PREVIEW_DIM)) != 0, 3] = 1.0
        original = (
            np.ascontiguousarray(packet.flags, dtype=np.uint16)
            & np.uint16(FLAG_MERGE_ORIGINAL)
        ) != 0
        if np.any(original):
            colors[original] = np.asarray((0.0, 0.0, 0.0, 1.0), dtype=np.float32)
        result[:auto_count, 0:4] = rects
        result[:auto_count, 4:8] = colors
        result[:auto_count, 8:12] = (
            np.ascontiguousarray(packet.diagonal_colors, dtype=np.float32) / 255.0
        )
        if len(packet.point_fill_colors) == auto_count:
            result[:auto_count, 12:16] = (
                np.ascontiguousarray(packet.point_fill_colors, dtype=np.float32) / 255.0
            )
        gl_widths = np.ascontiguousarray(packet.widths, dtype=np.float32)
        if packet.marker_mode == "box":
            gl_widths = np.where(gl_widths > 0.0, gl_widths + 0.5, 0.0).astype(
                np.float32,
                copy=False,
            )
        result[:auto_count, 16] = gl_widths
        result[:auto_count, 17] = packet_flags.astype(np.float32, copy=False)
        markers = np.full((auto_count,), marker, dtype=np.float32)
        if marker == 2.0 and len(packet.class_codes) == auto_count:
            class_codes = np.ascontiguousarray(packet.class_codes, dtype=np.uint8)
            markers[class_codes == np.uint8(CLASS_HORNET)] = 5.0
        result[:auto_count, 18] = markers
        result[:auto_count, 19] = max(0, min(255, int(packet.selected_alpha))) / 255.0
    if manual_count:
        points = np.ascontiguousarray(packet.manual_points, dtype=np.float32)
        radii = np.maximum(
            2.0,
            np.ascontiguousarray(packet.manual_sizes, dtype=np.float32) * 0.5,
        )
        start = auto_count
        stop = start + manual_count
        result[start:stop, 0:2] = points - radii[:, None]
        result[start:stop, 2:4] = points + radii[:, None]
        result[start:stop, 4:8] = (
            np.ascontiguousarray(packet.manual_colors, dtype=np.float32) / 255.0
        )
        result[start:stop, 8:12] = result[start:stop, 4:8]
        shapes = np.ascontiguousarray(packet.manual_shapes, dtype=np.uint8)
        result[start:stop, 16] = np.maximum(
            1.0,
            radii * np.where(shapes == 1, 0.2, 0.18),
        )
        if len(packet.manual_flags) == manual_count:
            result[start:stop, 17] = np.ascontiguousarray(
                packet.manual_flags,
                dtype=np.float32,
            )
        result[start:stop, 18] = np.where(
            shapes == 1,
            5.0,
            np.where(shapes == 2, 6.0, 4.0),
        )
        result[start:stop, 19] = max(0, min(255, int(packet.selected_alpha))) / 255.0
    extra_start = auto_count + manual_count
    if len(first_indices):
        count = len(first_indices)
        source = np.ascontiguousarray(packet.rects[first_indices], dtype=np.float32)
        target = result[extra_start : extra_start + count]
        target[:, 0:2] = source[:, 0:2] - 2.0
        target[:, 2:4] = source[:, 2:4] + 2.0
        target[:, 4:8] = np.asarray((0.0, 0.94, 0.94, 1.0), dtype=np.float32)
        target[:, 7] *= np.asarray(packet.colors[first_indices,3],dtype=np.float32)/255
        target[:, 8:12] = target[:, 4:8]
        target[:, 16] = np.maximum(
            2.0,
            np.ascontiguousarray(packet.widths[first_indices], dtype=np.float32),
        )
        target[:, 18] = 1.0
        extra_start += count
    if len(last_indices):
        count = len(last_indices)
        source = np.ascontiguousarray(packet.rects[last_indices], dtype=np.float32)
        target = result[extra_start : extra_start + count]
        target[:, 0:2] = source[:, 0:2] + 2.0
        target[:, 2:4] = np.maximum(source[:, 0:2] + 2.001, source[:, 2:4] - 2.0)
        target[:, 4:8] = np.asarray((0.0, 0.0, 0.0, 1.0), dtype=np.float32)
        target[:, 7] *= np.asarray(packet.colors[last_indices,3],dtype=np.float32)/255
        target[:, 8:12] = target[:, 4:8]
        target[:, 16] = np.maximum(
            3.0,
            np.ascontiguousarray(packet.widths[last_indices], dtype=np.float32) + 2.0,
        )
        target[:, 18] = 1.0
    return np.ascontiguousarray(result, dtype=np.float32)


def build_trail_instances(packet: FrameOverlayPacket) -> np.ndarray:
    count = int(len(packet.trail_segments))
    result = np.empty((count, 12), dtype=np.float32)
    if count:
        result[:, 0:4] = np.ascontiguousarray(packet.trail_segments, dtype=np.float32)
        result[:, 4:8] = (
            np.ascontiguousarray(packet.trail_colors, dtype=np.float32) / 255.0
        )
        result[:, 8] = np.ascontiguousarray(packet.trail_widths, dtype=np.float32)
        result[:, 9] = np.ascontiguousarray(packet.trail_styles, dtype=np.float32)
        if len(packet.trail_screen_space) == count:
            result[:, 10] = np.ascontiguousarray(
                packet.trail_screen_space,
                dtype=np.float32,
            )
        else:
            result[:, 10] = 0.0
        if len(packet.trail_offsets) == count:
            result[:, 11] = packet.trail_offsets
        else:
            from rendering.trail_styles import segment_offsets
            result[:, 11] = segment_offsets(packet.trail_segments)
    return np.ascontiguousarray(result, dtype=np.float32)


def build_text_instances(
    text: Iterable[TextInstance],
    atlas: GlyphAtlas,
) -> np.ndarray:
    instances = tuple(text)
    estimated = sum(len(instance.text) for instance in instances)
    result = np.empty((estimated, 20), dtype=np.float32)
    index = 0
    for instance in instances:
        key = (instance.text, instance.size, instance.weight, instance.italic,
               instance.rgba, instance.outline_rgba, instance.outline_width,
               instance.screen_offset_x, instance.screen_offset_y, instance.screen_space,
               instance.align_x, instance.runs)
        run = atlas.text_runs.get(key)
        if run is None:
            run = np.empty((len(instance.text), 20), dtype=np.float32)
            cursor = float(instance.screen_offset_x)
            base_y = float(instance.screen_offset_y)
            rgba = np.asarray(instance.rgba, dtype=np.float32) / 255.0
            outline_rgba = np.asarray(instance.outline_rgba, dtype=np.float32) / 255.0
            length = 0
            spans = instance.runs or ((instance.text, instance.weight, instance.italic),)
            glyphs = (atlas.glyph(char, instance.size, weight, italic)
                      for part, weight, italic in spans for char in part)
            for glyph in glyphs:
                if glyph is None:
                    continue
                left = cursor + glyph.bearing_x
                top = base_y - glyph.bearing_y
                run[length, 2:6] = (left, top, left + glyph.width, top + glyph.height)
                run[length, 6:10] = glyph.uv
                run[length, 10:14] = rgba
                run[length, 14:18] = outline_rgba
                run[length, 18] = max(0.0, float(instance.outline_width))
                run[length, 19] = 1.0 if instance.screen_space else 0.0
                length += 1
                cursor += glyph.advance
            run = run[:length].copy()
            if instance.align_x:
                run[:, (2, 4)] -= instance.align_x * (cursor - instance.screen_offset_x)
            atlas.text_runs[key] = run
            if len(atlas.text_runs) > 2048:
                atlas.text_runs.popitem(last=False)
        else:
            atlas.text_runs.move_to_end(key)
        end = index + len(run)
        result[index:end] = run
        result[index:end, 0:2] = (float(instance.x), float(instance.y))
        index = end
    return np.ascontiguousarray(result[:index], dtype=np.float32)
