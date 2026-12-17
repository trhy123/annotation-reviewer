"""Continuous Trail coverage on desktop OpenGL, with bounded supersampled tiles.

Each entity/mode owns its samples before its premultiplied layer is composited.
Independent segments therefore do not accumulate alpha at their round joins.
The coverage model is shared with qt_trail_raster: projected tapered capsules,
continuous endpoint attributes, and minimum-age ownership. It deliberately uses
SSAA: ordinary fragment discard does not acquire per-sample shading from MSAA.

Qt is imported lazily so the geometry/preparation helpers can be tested without
an OpenGL installation. Actual GL/FBO behavior still requires a hardware test.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import ctypes
import math
from typing import Any

import numpy as np

from rendering.trail_ribbon import (ribbons_from_shader_batches, shader_group_key,
                                    style_code, transform_ribbons, wave_join_ribbons)


GL_ARRAY_BUFFER = 0x8892
GL_BLEND = 0x0BE2
GL_CULL_FACE = 0x0B44
GL_DEPTH_TEST = 0x0B71
GL_DEPTH_FUNC = 0x0B74
GL_DEPTH_WRITEMASK = 0x0B72
GL_LEQUAL = 0x0203
GL_FLOAT = 0x1406
GL_FRAMEBUFFER = 0x8D40
GL_COLOR_BUFFER_BIT = 0x4000
GL_DEPTH_BUFFER_BIT = 0x0100
GL_SCISSOR_TEST = 0x0C11
GL_SCISSOR_BOX = 0x0C10
GL_TEXTURE0 = 0x84C0
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_MAG_FILTER = 0x2800
GL_NEAREST = 0x2600
GL_RGBA8 = 0x8058
GL_TRIANGLES = 0x0004
GL_ONE = 1
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_FUNC_ADD = 0x8006
GL_READ_FRAMEBUFFER = 0x8CA8
GL_READ_FRAMEBUFFER_BINDING = 0x8CAA
GL_COLOR_CLEAR_VALUE = 0x0C22
GL_DEPTH_CLEAR_VALUE = 0x0B73
GL_STENCIL_TEST = 0x0B90
GL_DITHER = 0x0BD0
GL_FRAMEBUFFER_SRGB = 0x8DB9
GL_SAMPLE_ALPHA_TO_COVERAGE = 0x809E
GL_SAMPLE_COVERAGE = 0x80A0


def coverage_sample_scale(widths, pixel_ratio=1.0):
    """Same bounded 2/4/8 per-axis sampling policy as the CPU renderer."""
    values = np.maximum(np.asarray(widths, dtype=float), 0.0) * float(pixel_ratio)
    positive = values[values > 0]
    if not len(positive):
        return 2
    if np.any(values == 0) or float(positive.min()) < .5:
        return 8
    return 4 if float(positive.min()) < 1.0 else 2


def temporal_slices(vertices, frames_per_block=256):
    """Stable slices with local time origins; never use absolute float32 frames.

Subdivision is only a VBO/cache boundary. All returned blocks still participate
in the same entity coverage layer, and retain their original distance offsets.
"""
    data = np.asarray(vertices, dtype=np.float64).reshape(-1, 7)
    if not len(data):
        return ()
    frame_order = np.argsort(np.minimum(data[:, 4], data[:, 5]), kind="stable")
    data = data[frame_order]
    block_ids = np.floor(np.minimum(data[:, 4], data[:, 5]) / int(frames_per_block)).astype(np.int64)
    cuts = np.r_[0, np.flatnonzero(block_ids[1:] != block_ids[:-1]) + 1, len(data)]
    return tuple((int(block_ids[a]), data[a:b]) for a, b in zip(cuts[:-1], cuts[1:]))


def project_segments(segments, matrix, draw_rect, output_size, *, screen_space=False):
    """Return physical target coordinates and a validity mask.

    Reject edges crossing the projective horizon; a finite endpoint pair alone
    is not enough to make such an edge safe to rasterize or bound.
    """
    values = np.asarray(segments, dtype=np.float64).reshape(-1, 4)
    if screen_space:
        return values.copy(), np.isfinite(values).all(axis=1)
    points = values.reshape(-1, 2)
    matrix = np.eye(3) if matrix is None else np.asarray(matrix, dtype=float).reshape(3, 3)
    homogeneous = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    denominators = homogeneous[:, 2].reshape(-1, 2)
    valid = (np.isfinite(homogeneous).all(axis=1).reshape(-1, 2).all(axis=1)
             & (np.abs(denominators).min(axis=1) > 1e-8)
             & (denominators[:, 0] * denominators[:, 1] > 0))
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        projected = homogeneous[:, :2] / homogeneous[:, 2, None]
        projected = np.asarray(draw_rect[:2]) + projected / np.asarray(output_size) * np.asarray(draw_rect[2:])
    projected = projected.reshape(-1, 4)
    valid &= np.isfinite(projected).all(axis=1)
    return projected, valid


_VERTEX = r"""
in highp vec2 a_unit;
in highp vec4 i_segment;
in highp float i_offset;
#ifdef TEMPORAL
in highp vec2 i_frames;
uniform highp vec4 u_near;
uniform highp vec4 u_far;
uniform highp vec4 u_width_style;
uniform highp vec4 u_clock;
uniform highp float u_after;
#else
in highp vec4 i_rgba0;
in highp vec4 i_rgba1;
in highp vec2 i_widths;
in highp vec2 i_ages;
in highp float i_style;
in highp float i_phase_length;
#endif
uniform highp vec3 u_matrix0;
uniform highp vec3 u_matrix1;
uniform highp vec3 u_matrix2;
uniform highp vec4 u_draw_rect;
uniform highp vec2 u_output_size;
uniform highp float u_screen_space;
uniform highp float u_pixel_ratio;
uniform highp vec2 u_tile_origin;
uniform highp vec2 u_tile_size;
flat out highp vec4 v_segment;
flat out highp vec4 v_rgba0;
flat out highp vec4 v_rgba1;
flat out highp vec2 v_widths;
flat out highp vec2 v_ages;
flat out highp vec3 v_pattern;
flat out highp float v_visible;

highp vec3 mapped(highp vec2 p) {
    if (u_screen_space > .5) return vec3(p, 1.0);
    highp vec3 q = vec3(p, 1.0);
    highp float denominator = dot(u_matrix2, q);
    highp vec2 output_point = vec2(dot(u_matrix0, q), dot(u_matrix1, q)) / denominator;
    return vec3(u_draw_rect.xy + output_point / u_output_size * u_draw_rect.zw, denominator);
}

void main() {
    highp vec2 left_source = i_segment.xy;
    highp vec2 right_source = i_segment.zw;
    highp float offset = i_offset;
    highp float style;
    highp float phase_length;
    v_visible = 1.0;
#ifdef TEMPORAL
    highp vec2 frames = i_frames;
    highp vec2 clip_t = vec2(0.0, 1.0);
    if (u_width_style.w < .5) {
        highp float lo = u_after > .5 ? u_clock.x : -1.0e30;
        highp float hi = u_after > .5 ? 1.0e30 : u_clock.x;
        if (u_clock.z > 0.0) {
            if (u_after > .5) hi = u_clock.x + u_clock.z;
            else lo = u_clock.x - u_clock.z;
        }
        highp float span = frames.y - frames.x;
        if (abs(span) > 1.0e-9) {
            if (max(frames.x, frames.y) <= lo || min(frames.x, frames.y) >= hi) v_visible = 0.0;
            highp vec2 clipped = clamp(frames, lo, hi);
            clip_t = (clipped - frames.x) / span;
            frames = clipped;
        } else if (frames.x < lo || frames.x > hi) v_visible = 0.0;
        v_ages = max(u_after > .5 ? frames - u_clock.x : u_clock.x - frames, vec2(0.0));
    } else {
        v_ages = max(u_clock.w - frames, vec2(0.0));
    }
    highp vec2 ratio = u_width_style.w > .5 ? vec2(0.0) : clamp(v_ages / max(u_clock.y, 1.0), 0.0, 1.0);
    v_widths = mix(vec2(u_width_style.x), vec2(u_width_style.y), ratio) * u_pixel_ratio;
    v_rgba0 = mix(u_near, u_far, ratio.x);
    v_rgba1 = mix(u_near, u_far, ratio.y);
    style = u_width_style.z;
    highp vec2 vector_source = right_source - left_source;
    offset += length(vector_source) * clip_t.x;
    phase_length = length(vector_source) * abs(clip_t.y - clip_t.x);
    right_source = left_source + vector_source * clip_t.y;
    left_source += vector_source * clip_t.x;
#else
    v_widths = max(i_widths, vec2(0.0)) * u_pixel_ratio;
    v_rgba0 = i_rgba0;
    v_rgba1 = i_rgba1;
    v_ages = i_ages;
    style = i_style;
    phase_length = i_phase_length;
#endif
    highp vec3 left = mapped(left_source);
    highp vec3 right = mapped(right_source);
    if (abs(left.z) < 1.0e-8 || abs(right.z) < 1.0e-8 || left.z * right.z <= 0.0) v_visible = 0.0;
    v_segment = vec4(left.xy, right.xy);
    highp vec2 vector = right.xy - left.xy;
    highp float length_px = length(vector);
    highp vec2 direction = length_px > 1.0e-8 ? vector / length_px : vec2(1.0, 0.0);
    highp vec2 normal = vec2(-direction.y, direction.x);
    highp float radius = max(v_widths.x, v_widths.y) * .5;
    if (radius <= 0.0) v_visible = 0.0;
    highp float wave_pad = style > 3.5 ? max(2.0 * u_pixel_ratio, max(v_widths.x, v_widths.y) * 2.0) : 0.0;
    v_pattern = vec3(offset, phase_length, style);
    // Cover both silhouette boundary samples. The fragment's common half-open
    // disk rule, not the conservative rectangle's triangle edge rule, decides
    // ownership (notably width=.75 at a four-sample exact boundary).
    highp float bound_radius = radius + wave_pad + 1.0;
    highp vec2 widget = mix(left.xy, right.xy, a_unit.x)
        + direction * (a_unit.x * 2.0 - 1.0) * bound_radius
        + normal * (a_unit.y * 2.0 - 1.0) * bound_radius;
    highp vec2 clip = (widget - u_tile_origin) / u_tile_size * 2.0 - 1.0;
    gl_Position = v_visible > .5 ? vec4(clip.x, -clip.y, 0.0, 1.0) : vec4(2.0, 2.0, 0.0, 1.0);
}
"""

_FRAGMENT = r"""
uniform highp vec2 u_tile_origin;
uniform highp vec2 u_target_size;
uniform highp float u_supersample;
uniform highp float u_pixel_ratio;
uniform highp float u_max_age;
flat in highp vec4 v_segment;
flat in highp vec4 v_rgba0;
flat in highp vec4 v_rgba1;
flat in highp vec2 v_widths;
flat in highp vec2 v_ages;
flat in highp vec3 v_pattern;
flat in highp float v_visible;
out highp vec4 frag_color;
#ifdef TEMPORAL
uniform highp vec4 u_near;
uniform highp vec4 u_far;
uniform highp vec4 u_width_style;
uniform highp vec4 u_clock;
#endif
bool disk_hit(highp vec2 delta, highp float radius) {
    highp float distance2 = dot(delta, delta);
    highp float radius2 = radius * radius;
    bool edge = abs(distance2 - radius2) <= 1.0e-7 * max(1.0, radius2);
    bool top_left = delta.y < 0.0 || (delta.y == 0.0 && delta.x < 0.0);
    return (distance2 < radius2 && !edge) || (edge && top_left);
}
void main() {
    if (v_visible < .5) discard;
    highp vec2 p = u_tile_origin + vec2(gl_FragCoord.x, u_target_size.y - gl_FragCoord.y) / u_supersample;
    highp vec2 vector = v_segment.zw - v_segment.xy;
    highp float length2 = dot(vector, vector);
    highp float length_px = sqrt(length2);
    highp float t;
    if (length2 > 1.0e-12) {
        t = clamp(dot(p - v_segment.xy, vector) / length2, 0.0, 1.0);
    } else {
        highp float required_width = 2.0 * length(p - v_segment.xy);
        highp float dw = v_widths.y - v_widths.x;
        highp float low = 0.0;
        highp float high = 1.0;
        if (abs(dw) < 1.0e-12) {
            if (required_width > v_widths.x) discard;
        } else {
            highp float crossing;
#ifdef TEMPORAL
            // Invert the age ramp, including its clamped far-at plateau.
            highp float desired_ratio = (required_width / u_pixel_ratio - u_width_style.x)
                / (u_width_style.y - u_width_style.x);
            highp float desired_age = desired_ratio * max(u_clock.y, 1.0);
            crossing = (desired_age - v_ages.x) / (v_ages.y - v_ages.x);
#else
            crossing = (required_width - v_widths.x) / dw;
#endif
            if (required_width <= min(v_widths.x, v_widths.y)) crossing = dw > 0.0 ? 0.0 : 1.0;
            if (required_width > max(v_widths.x, v_widths.y)) discard;
            if (dw > 0.0) low = max(0.0, crossing);
            else high = min(1.0, crossing);
        }
        if (low > high || low > 1.0 || high < 0.0) discard;
        if (!disk_hit(p - v_segment.xy, max(v_widths.x, v_widths.y) * .5)) discard;
        t = v_ages.y < v_ages.x ? high : low;
    }
    highp float age = max(0.0, mix(v_ages.x, v_ages.y, t));
#ifdef TEMPORAL
    highp float ratio = u_width_style.w > .5 ? 0.0 : clamp(age / max(u_clock.y, 1.0), 0.0, 1.0);
    highp float width = mix(u_width_style.x, u_width_style.y, ratio) * u_pixel_ratio;
#else
    highp float width = mix(v_widths.x, v_widths.y, t);
#endif
    if (width <= 0.0) discard;
    highp vec2 center = mix(v_segment.xy, v_segment.zw, t);
    highp float along = v_pattern.x + t * v_pattern.y;
    highp float phase_t = length2 > 1.0e-12 ? dot(p - v_segment.xy, vector) / length2 : t;
    highp float pattern_along = v_pattern.x + phase_t * v_pattern.y;
    highp float style = v_pattern.z;
    if (style > .5 && style < 1.5 && mod(pattern_along, 14.0) > 8.0) discard;
    if (style > 1.5 && style < 2.5 && mod(pattern_along, 7.0) > 2.5) discard;
    if (style > 2.5 && style < 3.5) {
        highp float phase = mod(pattern_along, 20.0);
        if (phase > 8.0 && (phase < 13.0 || phase > 15.5)) discard;
    }
    if (style > 3.5 && length2 > 1.0e-12) {
        highp vec2 normal = length_px > 1.0e-8 ? vec2(-vector.y, vector.x) / length_px : vec2(0.0, 1.0);
        center += normal * max(2.0 * u_pixel_ratio, width * 2.0) * sin(along * .7853981633974483);
    }
    // A stationary sample already passed the analytically solved feasible
    // radius interval. Re-testing its equality in float32 loses annulus samples.
    if (length2 > 1.0e-12 && !disk_hit(p - center, width * .5)) discard;
    // Keep covered far samples strictly in front of the cleared depth value.
    gl_FragDepth = min(.999999, age / max(u_max_age, 1.0) * .999999);
#ifdef TEMPORAL
    highp vec4 rgba = clamp(mix(u_near, u_far, ratio), 0.0, 1.0);
#else
    highp vec4 rgba = clamp(mix(v_rgba0, v_rgba1, t), 0.0, 1.0);
#endif
    // Alpha zero still owns a geometrically covered sample in this entity.
    frag_color = vec4(rgba.rgb * rgba.a, rgba.a);
}
"""

_COMPOSITE_VERTEX = r"""
in highp vec2 a_unit;
uniform highp vec2 u_tile_origin;
uniform highp vec2 u_tile_size;
uniform highp vec2 u_viewport;
void main() {
    highp vec2 widget = u_tile_origin + a_unit * u_tile_size;
    highp vec2 clip = widget / u_viewport * 2.0 - 1.0;
    gl_Position = vec4(clip.x, -clip.y, 0.0, 1.0);
}
"""

_COMPOSITE_FRAGMENT = r"""
uniform sampler2D u_layer;
uniform highp vec2 u_tile_origin;
uniform highp vec2 u_tile_size;
uniform highp vec2 u_viewport;
uniform int u_samples;
#if __VERSION__ < 130
uniform vec2 u_texture_size;
#endif
out highp vec4 frag_color;
void main() {
    ivec2 origin = ivec2(u_tile_origin.x, u_viewport.y - u_tile_origin.y - u_tile_size.y);
    ivec2 base = (ivec2(gl_FragCoord.xy) - origin) * u_samples;
    highp vec4 sum = vec4(0.0);
    for (int y = 0; y < u_samples; ++y) {
        for (int x = 0; x < u_samples; ++x) {
#if __VERSION__ < 130
            sum += texture2D(u_layer, (vec2(base + ivec2(x, y)) + 0.5) / u_texture_size);
#else
            sum += texelFetch(u_layer, base + ivec2(x, y), 0);
#endif
        }
    }
    frag_color = sum / float(u_samples * u_samples);
}
"""


@dataclass
class _Record:
    key: Any
    group: tuple
    data: np.ndarray
    segments: np.ndarray
    ages: np.ndarray | None
    widths: np.ndarray
    styles: np.ndarray
    temporal: Any = None
    origin: float = 0.0
    screen_space: bool = False
    buffer: Any = None
    projection_key: Any = None
    projected: np.ndarray | None = None
    valid: np.ndarray | None = None
    frame_low: np.ndarray | None = None
    frame_high: np.ndarray | None = None
    omitted_index: int = -1


class GlTrailRibbonRenderer:
    """One shared depth/coverage target, reused for all trajectory entities."""

    TILE_SIZE = 256
    _UNIT_QUAD = np.array(((0, 0), (1, 0), (1, 1), (0, 0), (1, 1), (0, 1)), np.float32)

    def __init__(self):
        self.records = OrderedDict()
        self.sources = OrderedDict()
        self.programs = {}
        self.quad = None
        self.vao = None
        self.scratch = None
        self.scratch_scale = 0
        self.last_error = ""
        self.last_metrics = {}
        self._last_packet = None
        self._had_wave_joins = False
        self._active_records = ()

    @staticmethod
    def _shader_version(context):
        if context.isOpenGLES():
            return "300 es"
        version = context.format().version()
        if version >= (3, 3):
            return "330"
        if version >= (3, 2):
            return "150"
        return "130" if version >= (3, 0) else "120"

    @staticmethod
    def _program(vertex, fragment, *, temporal=False):
        from PySide6.QtGui import QOpenGLContext
        from PySide6.QtOpenGL import QOpenGLShader, QOpenGLShaderProgram
        context = QOpenGLContext.currentContext()
        # Qt and strict core drivers need an explicit version before the
        # temporal variant's preprocessor definitions.
        language = GlTrailRibbonRenderer._shader_version(context)
        version = f"#version {language}\n"
        if language == "120":
            # Every vertex of a segment carries identical stroke data, so interpolation
            # is constant even in a compatibility context without flat qualifiers.
            vertex = vertex.replace("flat out ", "varying ").replace("in highp ", "attribute highp ")
            fragment = fragment.replace("flat in ", "varying ").replace("out highp vec4 frag_color;", "")
            fragment = fragment.replace("frag_color", "gl_FragColor")
        if language in ("120", "130"):
            vertex = vertex.replace("highp ", "")
            fragment = fragment.replace("highp ", "")
        defines = "#define TEMPORAL\n" if temporal else ""
        program = QOpenGLShaderProgram()
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, version + defines + vertex):
            raise RuntimeError("Continuous Trail vertex shader: " + program.log())
        if not program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, version + defines + fragment):
            raise RuntimeError("Continuous Trail fragment shader: " + program.log())
        if not program.link():
            raise RuntimeError("Continuous Trail program: " + program.log())
        return program

    def initialize(self):
        if self.quad is not None:
            return
        from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLVertexArrayObject
        self.programs[False] = self._program(_VERTEX, _FRAGMENT)
        self.programs[True] = self._program(_VERTEX, _FRAGMENT, temporal=True)
        self.programs["composite"] = self._program(_COMPOSITE_VERTEX, _COMPOSITE_FRAGMENT)
        self.vao = QOpenGLVertexArrayObject()
        if not self.vao.create():
            raise RuntimeError("Could not create the continuous Trail VAO")
        self.quad = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        if not self.quad.create():
            self.quad = None
            raise RuntimeError("Could not create the continuous Trail unit buffer")
        self.quad.setUsagePattern(QOpenGLBuffer.UsagePattern.StaticDraw)
        self.quad.bind()
        self.quad.allocate(self._UNIT_QUAD.tobytes(), self._UNIT_QUAD.nbytes)
        self.quad.release()

    def destroy(self):
        for record in self.records.values():
            if record.buffer is not None:
                record.buffer.destroy()
        self.records.clear()
        self.sources.clear()
        self.scratch = None
        self.scratch_scale = 0
        if self.quad is not None:
            self.quad.destroy()
        if self.vao is not None:
            self.vao.destroy()
        self.quad = self.vao = None
        self.programs.clear()
        self._last_packet = None
        self._active_records = ()

    def _records_for_packet(self, packet, wave_joins=()):
        """Cache immutable source blocks; time changes do not re-upload them."""
        from rendering.trail_ribbon import ribbon_signature
        if packet is self._last_packet and not (self._had_wave_joins or wave_joins):
            return self._active_records
        self._had_wave_joins = bool(wave_joins)
        active = []
        live_sources = set()
        for batch in (*getattr(packet, "ribbon_batches", ()), *wave_joins):
            # Geometry-only cache tokens cannot authorize stale appearance data.
            signature = ribbon_signature((batch,))
            key = ("evaluated", batch.key, signature)
            record = self.records.get(key)
            if record is None:
                # Farther instances first; for exact ties the earlier source
                # primitive is submitted last and wins GL_LEQUAL, matching CPU.
                order = np.lexsort((-np.arange(len(batch.ages)), -np.max(batch.ages, axis=1)))
                phase_lengths = getattr(batch, "phase_lengths", None)
                if phase_lengths is None:
                    phase_lengths = np.linalg.norm(batch.segments[:, 2:] - batch.segments[:, :2], axis=1)
                data = np.column_stack((batch.segments, batch.rgba0, batch.rgba1,
                    batch.widths, batch.ages, batch.offsets, batch.styles, phase_lengths))[order].astype(np.float32)
                record = _Record(key, batch.key, np.ascontiguousarray(data),
                    np.asarray(batch.segments[order], float), np.asarray(batch.ages[order], float),
                    np.asarray(batch.widths[order], float), np.asarray(batch.styles[order]),
                    screen_space=batch.screen_space)
                self.records[key] = record
            active.append(record)
        for batch in getattr(packet, "shader_trails", ()):
            source_key = batch.key
            live_sources.add(source_key)
            blocks = self.sources.get(source_key)
            if blocks is None:
                blocks = temporal_slices(batch.vertices)
                self.sources[source_key] = blocks
            for block_number, source in blocks:
                key = ("temporal", source_key, block_number, batch.mode)
                record = self.records.get(key)
                if record is None:
                    source = source if batch.mode != "after" else source[::-1].copy()
                    origin = float(np.min(source[:, 4:6]))
                    data = source.copy()
                    data[:, 4:6] -= origin
                    record = _Record(key, shader_group_key(batch),
                        np.ascontiguousarray(data, np.float32), source[:, :4], None,
                        np.array((batch.spec.near_width, batch.spec.far_width), float),
                        np.array((style_code(batch.spec.line_style),), np.uint8),
                        temporal=batch, origin=origin)
                    frames_ascending = source[:, 4:6] if batch.mode != "after" else source[::-1, 4:6]
                    record.frame_low = np.minimum(frames_ascending[:, 0], frames_ascending[:, 1])
                    record.frame_high = np.maximum(frames_ascending[:, 0], frames_ascending[:, 1])
                    self.records[key] = record
                else:
                    record.temporal = batch
                    record.widths = np.array((batch.spec.near_width, batch.spec.far_width), float)
                    record.styles = np.array((style_code(batch.spec.line_style),), np.uint8)
                active.append(record)
        # The CPU contract inserts the far-at kink as a geometric endpoint.
        # Preserve its capsule envelope on GL too: replace only the crossing
        # source edge with two tiny dynamic records, retaining all other VBOs.
        from rendering.trail_styles import trail_fade_distance
        ramp_records = []
        for record in active:
            record.omitted_index = -1
            batch = record.temporal
            if batch is None or batch.spec.simple or not len(record.data):
                continue
            spec = batch.spec
            distance = trail_fade_distance(packet.frame_id, batch.mode,
                (batch.first_frame, batch.last_frame), spec.frame_limit, spec.far_at)
            cut = float(packet.frame_id) + (distance if batch.mode == 'after' else -distance)
            ascending_index = int(np.searchsorted(record.frame_low, cut, side='right')) - 1
            if not (0 <= ascending_index < len(record.data)
                    and record.frame_low[ascending_index] < cut < record.frame_high[ascending_index]):
                continue
            index = len(record.data) - 1 - ascending_index if batch.mode == 'after' else ascending_index
            start, stop = self._visible(record, packet.frame_id)
            if not start <= index < stop:
                continue
            record.omitted_index = index
            key = ('ramp-kink', record.key, cut)
            replacement = self.records.get(key)
            if replacement is None:
                row = np.array(record.data[index], dtype=float)
                row[:4] = record.segments[index]
                row[4:6] += record.origin
                fraction = (cut - row[4]) / (row[5] - row[4])
                point = row[:2] + (row[2:4] - row[:2]) * fraction
                distance_offset = np.linalg.norm(row[2:4] - row[:2]) * fraction
                source = np.array((np.r_[row[:2], point, row[4], cut, row[6]],
                                   np.r_[point, row[2:4], cut, row[5], row[6] + distance_offset]))
                if batch.mode == 'after':
                    source = source[::-1].copy()
                origin = float(np.min(source[:, 4:6]))
                data = source.copy(); data[:, 4:6] -= origin
                replacement = _Record(key, record.group, np.ascontiguousarray(data, np.float32),
                    source[:, :4], None, record.widths, record.styles, temporal=batch, origin=origin)
                frames = source[:, 4:6] if batch.mode != 'after' else source[::-1, 4:6]
                replacement.frame_low = np.minimum(frames[:, 0], frames[:, 1])
                replacement.frame_high = np.maximum(frames[:, 0], frames[:, 1])
                self.records[key] = replacement
            ramp_records.append(replacement)
        active.extend(ramp_records)
        keep = {record.key for record in active}
        for key in tuple(self.records):
            if key not in keep:
                record = self.records.pop(key)
                if record.buffer is not None:
                    record.buffer.destroy()
        for key in tuple(self.sources):
            if key not in live_sources:
                self.sources.pop(key)
        self._last_packet = packet
        self._active_records = tuple(active)
        return self._active_records

    @staticmethod
    def _record_age(record, frame):
        if record.temporal is None:
            return max(1.0, float(np.max(record.ages))) if len(record.ages) else 1.0
        batch = record.temporal
        if batch.spec.simple:
            age = float(batch.last_frame) - float(record.frame_low[0])
        elif batch.mode == "after":
            age = float(record.frame_high[-1]) - float(frame)
        else:
            age = float(frame) - float(record.frame_low[0])
        return max(1., age)

    @staticmethod
    def _span_age(record, start, stop, frame):
        if record.temporal is None:
            return max(1., float(np.max(record.ages[start:stop])))
        frames = record.data[[start, stop - 1], 4:6].astype(np.float64) + record.origin
        batch = record.temporal
        if batch.spec.simple:
            return max(1., float(batch.last_frame) - float(frames.min()))
        if batch.mode == 'after':
            return max(1., float(frames.max()) - float(frame))
        return max(1., float(frame) - float(frames.min()))

    @staticmethod
    def _visible_widths(record, start, stop, frame):
        if record.temporal is None:
            return record.widths[start:stop]
        from rendering.trail_styles import trail_fade_distance
        batch = record.temporal
        spec = batch.spec
        if spec.simple:
            return np.array((spec.near_width,), float)
        if batch.mode == 'after':
            first = float(record.frame_low[len(record.data) - stop])
            last = float(record.frame_high[len(record.data) - 1 - start])
            ages = np.maximum((first - float(frame), last - float(frame)), 0.)
        else:
            first = float(record.frame_low[start])
            last = float(record.frame_high[stop - 1])
            ages = np.maximum((float(frame) - last, float(frame) - first), 0.)
        if spec.frame_limit is not None:
            ages = np.minimum(ages, max(1., float(spec.frame_limit)))
        distance = trail_fade_distance(frame, batch.mode, (batch.first_frame, batch.last_frame), spec.frame_limit, spec.far_at)
        return float(spec.near_width) + (float(spec.far_width) - float(spec.near_width)) * np.clip(ages / distance, 0., 1.)

    @staticmethod
    def _visible(record, frame):
        if record.temporal is None or record.temporal.spec.simple:
            return (0, len(record.data))
        spec = record.temporal.spec
        if record.temporal.mode == "after":
            lo, hi = float(frame), (float(frame) + max(1., spec.frame_limit) if spec.frame_limit is not None else np.inf)
        else:
            lo, hi = (float(frame) - max(1., spec.frame_limit) if spec.frame_limit is not None else -np.inf), float(frame)
        left = int(np.searchsorted(record.frame_high, lo, side="left"))
        right = int(np.searchsorted(record.frame_low, hi, side="right"))
        if record.temporal.mode == "after":
            return len(record.data) - right, len(record.data) - left
        return left, right

    @staticmethod
    def _uniform(gl, program, name, value):
        location = program.uniformLocation(name)
        if location < 0:
            return
        if isinstance(value, (tuple, list, np.ndarray)):
            values = tuple(map(float, value))
            getattr(gl, "glUniform%df" % len(values))(location, *values)
        else:
            gl.glUniform1f(location, float(value))

    def _scratch(self, scale):
        if self.scratch is not None and self.scratch_scale == scale:
            return self.scratch
        from PySide6.QtOpenGL import QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat
        fmt = QOpenGLFramebufferObjectFormat()
        fmt.setAttachment(QOpenGLFramebufferObject.Attachment.CombinedDepthStencil)
        fmt.setInternalTextureFormat(GL_RGBA8)
        fmt.setSamples(0)
        size = self.TILE_SIZE * scale
        target = QOpenGLFramebufferObject(size, size, fmt)
        if not target.isValid():
            raise RuntimeError("Could not allocate continuous Trail supersampling target")
        self.scratch = target
        self.scratch_scale = scale
        return target

    def _draw_record(self, gl, record, start, stop, common, frame):
        from PySide6.QtOpenGL import QOpenGLBuffer
        upload_bytes = 0
        if record.buffer is None:
            record.buffer = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            if not record.buffer.create():
                record.buffer = None
                raise RuntimeError("Could not allocate continuous Trail geometry buffer")
            record.buffer.setUsagePattern(QOpenGLBuffer.UsagePattern.StaticDraw)
            record.buffer.bind()
            record.buffer.allocate(record.data.tobytes(), record.data.nbytes)
            record.buffer.release()
            upload_bytes = record.data.nbytes
        temporal = record.temporal is not None
        program = self.programs[temporal]
        program.bind()
        for name, value in common.items():
            self._uniform(gl, program, name, value)
        self._uniform(gl, program, "u_screen_space", float(record.screen_space))
        if temporal:
            from rendering.trail_styles import trail_fade_distance
            batch = record.temporal
            spec = batch.spec
            distance = trail_fade_distance(frame, batch.mode, (batch.first_frame, batch.last_frame), spec.frame_limit, spec.far_at)
            self._uniform(gl, program, "u_near", np.asarray((*batch.color.near_rgb, spec.near_alpha)) / 255.)
            self._uniform(gl, program, "u_far", np.asarray((*batch.color.far_rgb, spec.far_alpha)) / 255.)
            self._uniform(gl, program, "u_width_style", (spec.near_width, spec.far_width, style_code(spec.line_style), float(spec.simple)))
            self._uniform(gl, program, "u_clock", (float(frame) - record.origin, distance,
                float(spec.frame_limit) if spec.frame_limit is not None else -1., float(batch.last_frame) - record.origin))
            self._uniform(gl, program, "u_after", float(batch.mode == "after"))
            attributes = (("i_segment", 0, 4), ("i_frames", 4, 2), ("i_offset", 6, 1))
        else:
            attributes = (("i_segment", 0, 4), ("i_rgba0", 4, 4), ("i_rgba1", 8, 4),
                ("i_widths", 12, 2), ("i_ages", 14, 2), ("i_offset", 16, 1), ("i_style", 17, 1),
                ("i_phase_length", 18, 1))
        unit_location = program.attributeLocation("a_unit")
        self.quad.bind()
        program.enableAttributeArray(unit_location)
        program.setAttributeBuffer(unit_location, GL_FLOAT, 0, 2, 8)
        gl.glVertexAttribDivisor(unit_location, 0)
        self.quad.release()
        record.buffer.bind()
        enabled = []
        stride = record.data.shape[1] * 4
        try:
            for name, offset, count in attributes:
                location = program.attributeLocation(name)
                if location < 0:
                    continue
                program.enableAttributeArray(location)
                program.setAttributeBuffer(location, GL_FLOAT, int(start * stride + offset * 4), count, stride)
                gl.glVertexAttribDivisor(location, 1)
                enabled.append(location)
            gl.glDrawArraysInstanced(GL_TRIANGLES, 0, 6, int(stop - start))
        finally:
            for location in enabled:
                gl.glVertexAttribDivisor(location, 0)
                program.disableAttributeArray(location)
            record.buffer.release()
            program.disableAttributeArray(unit_location)
            program.release()
        return int(upload_bytes)

    def _composite(self, gl, target, framebuffer, viewport, origin, size, scale):
        gl.glBindFramebuffer(GL_FRAMEBUFFER, int(framebuffer))
        gl.glViewport(0, 0, *map(int, viewport))
        gl.glDisable(GL_DEPTH_TEST)
        gl.glDepthMask(False)
        gl.glEnable(GL_BLEND)
        gl.glBlendEquationSeparate(GL_FUNC_ADD, GL_FUNC_ADD)
        gl.glBlendFuncSeparate(GL_ONE, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
        gl.glActiveTexture(GL_TEXTURE0)
        gl.glBindTexture(GL_TEXTURE_2D, int(target.texture()))
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
        program = self.programs["composite"]
        program.bind()
        for name, value in (("u_tile_origin", origin), ("u_tile_size", size), ("u_viewport", viewport)):
            self._uniform(gl, program, name, value)
        self._uniform(gl, program, "u_texture_size", (target.width(), target.height()))
        gl.glUniform1i(program.uniformLocation("u_layer"), 0)
        gl.glUniform1i(program.uniformLocation("u_samples"), int(scale))
        location = program.attributeLocation("a_unit")
        self.quad.bind()
        program.enableAttributeArray(location)
        program.setAttributeBuffer(location, GL_FLOAT, 0, 2, 8)
        gl.glVertexAttribDivisor(location, 0)
        try:
            gl.glDrawArrays(GL_TRIANGLES, 0, 6)
        finally:
            program.disableAttributeArray(location)
            self.quad.release()
            program.release()
            gl.glBindTexture(GL_TEXTURE_2D, 0)

    def render(self, packet, *, draw_rect, viewport, framebuffer, source_to_output=None,
               output_size=None, pixel_ratio=1.0):
        """Render trajectories only. Failure is explicit; no old segment fallback."""
        from PySide6.QtGui import QOpenGLContext
        from rendering.gl_overlay_renderer import GlStateGuard
        context = QOpenGLContext.currentContext()
        if context is None:
            raise RuntimeError("No current GL context for continuous Trail rendering")
        gl = context.extraFunctions()
        guard = GlStateGuard(gl, viewport=(0, 0, int(viewport[0]), int(viewport[1])))
        depth_func = guard._scalar(gl.glGetIntegerv(GL_DEPTH_FUNC), GL_LEQUAL)
        depth_mask = bool(guard._scalar(gl.glGetIntegerv(GL_DEPTH_WRITEMASK), 1))
        cull = bool(gl.glIsEnabled(GL_CULL_FACE))
        additional_enables = {name: bool(gl.glIsEnabled(name)) for name in
            (GL_STENCIL_TEST, GL_DITHER, GL_FRAMEBUFFER_SRGB, GL_SAMPLE_ALPHA_TO_COVERAGE, GL_SAMPLE_COVERAGE)}
        read_framebuffer = guard._scalar(gl.glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING))
        # Use an explicit typed destination for multivalue queries. PySide's
        # one-argument overload can access-violate on Windows (see GlStateGuard).
        get_float_address = context.getProcAddress(b"glGetFloatv")
        get_int_address = context.getProcAddress(b"glGetIntegerv")
        if not get_float_address or not get_int_address:
            raise RuntimeError("Could not query GL clear and scissor state for continuous Trail rendering")
        function_type = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
        get_float = function_type(None, ctypes.c_uint, ctypes.POINTER(ctypes.c_float))(int(get_float_address))
        get_int = function_type(None, ctypes.c_uint, ctypes.POINTER(ctypes.c_int))(int(get_int_address))
        clear_color = (ctypes.c_float * 4)()
        clear_depth = (ctypes.c_float * 1)()
        scissor_box = (ctypes.c_int * 4)()
        get_float(GL_COLOR_CLEAR_VALUE, clear_color)
        get_float(GL_DEPTH_CLEAR_VALUE, clear_depth)
        get_int(GL_SCISSOR_BOX, scissor_box)
        uploads = calls = tiles = sample_pixels = clear_pixels = 0
        sample_counts = set()
        try:
            self.initialize()
            groups = OrderedDict()
            output_size = output_size or packet.image_size
            source_matrix = np.eye(3) if source_to_output is None else np.asarray(source_to_output, float).reshape(3, 3)
            reference_matrix = getattr(packet, "shader_trail_to_source", None)
            temporal_matrix = source_matrix if reference_matrix is None else source_matrix @ np.asarray(reference_matrix, float).reshape(3, 3)
            wave_batches = tuple(batch for batch in getattr(packet, "ribbon_batches", ()) if np.any(batch.styles == 4))
            temporal_waves = tuple(batch for batch in getattr(packet, "shader_trails", ()) if style_code(batch.spec.line_style) == 4)
            if temporal_waves:
                evaluated = ribbons_from_shader_batches(temporal_waves, packet.frame_id)
                wave_batches += transform_ribbons(evaluated, reference_matrix)
            if wave_batches:
                to_viewport = np.array(((draw_rect[2]/output_size[0], 0., draw_rect[0]),
                                        (0., draw_rect[3]/output_size[1], draw_rect[1]),
                                        (0., 0., 1.)))
                wave_joins = wave_join_ribbons(wave_batches, to_viewport @ source_matrix, pixel_ratio)
            else:
                wave_joins = ()
            records = self._records_for_packet(packet, wave_joins)
            for record in records:
                start, stop = self._visible(record, packet.frame_id)
                if stop <= start:
                    continue
                matrix = temporal_matrix if record.temporal is not None else source_matrix
                projection_key = (tuple(matrix.ravel()), tuple(draw_rect), tuple(output_size), bool(record.screen_space))
                if record.projection_key != projection_key:
                    record.projected, record.valid = project_segments(record.segments, matrix, draw_rect, output_size, screen_space=record.screen_space)
                    record.projection_key = projection_key
                points = record.projected[start:stop][record.valid[start:stop]].reshape(-1, 2)
                if not len(points):
                    continue
                width = float(np.max(self._visible_widths(record, start, stop, packet.frame_id))) * pixel_ratio
                if width <= 0:
                    continue
                pad = width * .5 + (max(2. * pixel_ratio, width * 2.) if np.any(record.styles == 4) else 0.) + 1.
                lower, upper = points.min(axis=0) - pad, points.max(axis=0) + pad
                lower = np.clip(np.floor(lower), (0, 0), viewport).astype(np.int64)
                upper = np.clip(np.ceil(upper), (0, 0), viewport).astype(np.int64)
                if np.any(upper <= lower):
                    continue
                spans = ((start, stop),)
                if start <= record.omitted_index < stop:
                    spans = ((start, record.omitted_index), (record.omitted_index + 1, stop))
                for a, b in spans:
                    if a < b:
                        groups.setdefault(record.group, []).append((record, a, b, matrix, lower, upper))
            self.vao.bind()
            gl.glDisable(GL_CULL_FACE)
            gl.glDisable(GL_SCISSOR_TEST)
            for name in additional_enables:
                gl.glDisable(name)
            gl.glColorMask(True, True, True, True)
            for entries in groups.values():
                entries.reverse()
                entries.sort(key=lambda item: -self._span_age(item[0], item[1], item[2], packet.frame_id))
                max_age = max(self._span_age(item[0], item[1], item[2], packet.frame_id) for item in entries)
                scale = max(coverage_sample_scale(self._visible_widths(item[0], item[1], item[2], packet.frame_id), pixel_ratio) for item in entries)
                sample_counts.add(scale)
                target = self._scratch(scale)
                lower = np.min([item[4] for item in entries], axis=0)
                upper = np.max([item[5] for item in entries], axis=0)
                for y in range(int(lower[1]), int(upper[1]), self.TILE_SIZE):
                    for x in range(int(lower[0]), int(upper[0]), self.TILE_SIZE):
                        w, h = min(self.TILE_SIZE, int(upper[0]) - x), min(self.TILE_SIZE, int(upper[1]) - y)
                        relevant = [item for item in entries if item[4][0] < x + w and item[5][0] > x and item[4][1] < y + h and item[5][1] > y]
                        if not relevant:
                            continue
                        gl.glBindFramebuffer(GL_FRAMEBUFFER, int(target.handle()))
                        gl.glViewport(0, 0, w * scale, h * scale)
                        gl.glDisable(GL_BLEND)
                        gl.glEnable(GL_DEPTH_TEST)
                        gl.glDepthFunc(GL_LEQUAL)
                        gl.glDepthMask(True)
                        gl.glClearColor(0., 0., 0., 0.)
                        gl.glClearDepthf(1.)
                        # Some Windows drivers leave texels from the previous
                        # tile after a whole-attachment clear. Clear the same
                        # bounded rectangle used by this tile's resolve.
                        gl.glEnable(GL_SCISSOR_TEST)
                        gl.glScissor(0, 0, w * scale, h * scale)
                        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
                        gl.glDisable(GL_SCISSOR_TEST)
                        for record, start, stop, matrix, _a, _b in relevant:
                            common = {"u_matrix0": matrix[0], "u_matrix1": matrix[1], "u_matrix2": matrix[2],
                                "u_draw_rect": draw_rect, "u_output_size": output_size,
                                "u_pixel_ratio": pixel_ratio, "u_tile_origin": (x, y), "u_tile_size": (w, h),
                                "u_target_size": (w * scale, h * scale), "u_supersample": scale, "u_max_age": max_age}
                            uploads += self._draw_record(gl, record, start, stop, common, packet.frame_id)
                            calls += 1
                        self._composite(gl, target, framebuffer, viewport, (x, y), (w, h), scale)
                        calls += 1
                        tiles += 1
                        sample_pixels += w * h * scale * scale
                        clear_pixels += w * h * scale * scale
            self.last_error = ""
            self.last_metrics = {"upload_bytes": uploads, "draw_calls": calls, "tiles": tiles,
                                 "cached_blocks": len(records), "supersample": self.scratch_scale,
                                 "sample_counts": tuple(sorted(sample_counts)), "sample_pixels": sample_pixels,
                                 "scratch_clear_pixels": clear_pixels}
            return self.last_metrics
        except Exception as exc:
            self.last_error = str(exc)
            raise RuntimeError("Continuous Trail GL rendering failed; use the continuous Qt renderer: " + str(exc)) from exc
        finally:
            gl.glDepthFunc(depth_func)
            gl.glDepthMask(depth_mask)
            gl.glClearColor(*map(float, clear_color))
            gl.glClearDepthf(float(clear_depth[0]))
            gl.glScissor(*map(int, scissor_box))
            (gl.glEnable if cull else gl.glDisable)(GL_CULL_FACE)
            for name, enabled in additional_enables.items():
                (gl.glEnable if enabled else gl.glDisable)(name)
            guard.restore()
            gl.glBindFramebuffer(GL_READ_FRAMEBUFFER, read_framebuffer)
