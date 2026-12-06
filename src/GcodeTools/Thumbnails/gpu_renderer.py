import functools
import math
import numpy as np
import wgpu
from PIL import Image

_WGSL = r"""
struct Camera { view: mat4x4<f32>, center: vec2<f32>, focal_length: f32, perspective: f32, viewport: vec2<f32>, near: f32, far: f32 };
@group(0) @binding(0) var<uniform> camera: Camera;

struct Segment {
    @builtin(position) pixel: vec4<f32>, @location(0) @interpolate(flat) start_point: vec3<f32>, @location(1) @interpolate(flat) end_point: vec3<f32>,
    @location(2) @interpolate(flat) radius: f32, @location(3) @interpolate(flat) color: vec3<f32>,
};

fn is_perspective() -> bool { return camera.perspective > 0.5; }
fn projection_divisor(depth: f32) -> f32 { return select(1.0, max(depth, camera.near * 0.5), is_perspective()); }
fn to_screen(point: vec3<f32>) -> vec2<f32> {
    let divisor = projection_divisor(point.z);
    return vec2<f32>(camera.center.x + camera.focal_length * point.x / divisor, camera.center.y - camera.focal_length * point.y / divisor);
}

@vertex
fn vs_main(@builtin(vertex_index) corner_index: u32, @location(0) start_world: vec3<f32>, @location(1) radius: f32, @location(2) end_world: vec3<f32>, @location(3) color: vec4<f32>) -> Segment {
    var quad_corners = array<vec2<f32>, 6>(vec2<f32>(-1.0, -1.0), vec2<f32>(1.0, -1.0), vec2<f32>(1.0, 1.0), vec2<f32>(-1.0, -1.0), vec2<f32>(1.0, 1.0), vec2<f32>(-1.0, 1.0));
    let start_point = (camera.view * vec4<f32>(start_world, 1.0)).xyz;
    let end_point = (camera.view * vec4<f32>(end_world, 1.0)).xyz;
    let screen_start = to_screen(start_point);
    let screen_end = to_screen(end_point);
    let antialiasing_margin = 1.5;
    let half_width = camera.focal_length * radius / projection_divisor(min(start_point.z, end_point.z)) + antialiasing_margin;
    let screen_length = length(screen_end - screen_start);
    let along = select(vec2<f32>(1.0, 0.0), (screen_end - screen_start) / screen_length, screen_length > 1e-4);
    let across = vec2<f32>(-along.y, along.x);
    let corner = quad_corners[corner_index];
    let pixel = select(screen_start, screen_end, corner.x > 0.0) + along * (half_width * corner.x) + across * (half_width * corner.y);
    let depth_replaced_by_fragment_shader = 0.5;
    let clip_position = vec4<f32>(pixel.x / camera.viewport.x * 2.0 - 1.0, 1.0 - pixel.y / camera.viewport.y * 2.0, depth_replaced_by_fragment_shader, 1.0);
    return Segment(clip_position, start_point, end_point, radius, color.rgb);
}

struct Pixel { @location(0) color: vec4<f32>, @builtin(frag_depth) depth: f32 };

fn ray_capsule_distance(origin: vec3<f32>, direction: vec3<f32>, start_point: vec3<f32>, end_point: vec3<f32>, radius: f32) -> f32 {
    let missed = -1.0;
    let axis = end_point - start_point;
    let start_to_origin = origin - start_point;
    let axis_length_squared = dot(axis, axis);
    let axis_dot_direction = dot(axis, direction);
    let axis_dot_origin = dot(axis, start_to_origin);
    let quadratic_a = axis_length_squared - axis_dot_direction * axis_dot_direction;
    var cap_center_to_origin = start_to_origin;
    if (quadratic_a > 1e-12) {
        let quadratic_b = axis_length_squared * dot(direction, start_to_origin) - axis_dot_origin * axis_dot_direction;
        let quadratic_c = axis_length_squared * dot(start_to_origin, start_to_origin) - axis_dot_origin * axis_dot_origin - radius * radius * axis_length_squared;
        let discriminant = quadratic_b * quadratic_b - quadratic_a * quadratic_c;
        if (discriminant < 0.0) { return missed; }
        let hit_distance = (-quadratic_b - sqrt(discriminant)) / quadratic_a;
        let position_along_axis = axis_dot_origin + hit_distance * axis_dot_direction;
        if (position_along_axis > 0.0 && position_along_axis < axis_length_squared) { return hit_distance; }
        if (position_along_axis > 0.0) { cap_center_to_origin = origin - end_point; }
    } else if (axis_dot_direction < 0.0) { cap_center_to_origin = origin - end_point; }
    let cap_b = dot(direction, cap_center_to_origin);
    let cap_discriminant = cap_b * cap_b - (dot(cap_center_to_origin, cap_center_to_origin) - radius * radius);
    return select(missed, -cap_b - sqrt(cap_discriminant), cap_discriminant > 0.0);
}

@fragment
fn fs_main(segment: Segment) -> Pixel {
    let screen_x = (segment.pixel.x - camera.center.x) / camera.focal_length;
    let screen_y = -(segment.pixel.y - camera.center.y) / camera.focal_length;
    let ray_origin = select(vec3<f32>(screen_x, screen_y, 0.0), vec3<f32>(0.0), is_perspective());
    let ray_direction = select(vec3<f32>(0.0, 0.0, 1.0), normalize(vec3<f32>(screen_x, screen_y, 1.0)), is_perspective());
    let hit_distance = ray_capsule_distance(ray_origin, ray_direction, segment.start_point, segment.end_point, segment.radius);
    if (hit_distance < 0.0) { discard; }
    let hit = ray_origin + ray_direction * hit_distance;
    let axis = segment.end_point - segment.start_point;
    let nearest_on_axis = clamp(dot(hit - segment.start_point, axis) / max(dot(axis, axis), 1e-10), 0.0, 1.0);
    let normal = (hit - (segment.start_point + axis * nearest_on_axis)) / segment.radius;
    let diffuse = clamp(dot(normal, normalize(vec3<f32>(-0.35, 0.55, -0.75))), 0.0, 1.0);
    let rgb = clamp(segment.color * (0.45 + 0.65 * diffuse) + vec3<f32>(pow(diffuse, 12.0) * 0.18), vec3<f32>(0.0), vec3<f32>(1.0));
    let linear_depth = (hit.z - camera.near) / (camera.far - camera.near);
    let perspective_depth = (camera.far / (camera.far - camera.near)) * (1.0 - camera.near / max(hit.z, 1e-6));
    return Pixel(vec4<f32>(rgb, 1.0), clamp(select(linear_depth, perspective_depth, is_perspective()), 0.0, 1.0));
}
"""

INSTANCE_ATTRIBUTES = [('float32x3', 0), ('float32', 12), ('float32x3', 16), ('unorm8x4', 28)]
FIT_FILL_FRACTION = 0.94


@functools.cache
def get_context():
    adapter = wgpu.gpu.request_adapter_sync(power_preference='high-performance')
    device = adapter.request_device_sync()
    shader = device.create_shader_module(code=_WGSL)
    pipeline = device.create_render_pipeline(layout='auto', depth_stencil={'format': 'depth32float', 'depth_write_enabled': True, 'depth_compare': 'less'},
        vertex={'module': shader, 'entry_point': 'vs_main', 'buffers': [{'array_stride': 32, 'step_mode': 'instance',
            'attributes': [{'format': f, 'offset': o, 'shader_location': i} for i, (f, o) in enumerate(INSTANCE_ATTRIBUTES)]}]},
        fragment={'module': shader, 'entry_point': 'fs_main', 'targets': [{'format': 'rgba8unorm'}]})
    return adapter, device, pipeline


def render(objects: list, *, yaw: float, pitch: float, fov: float, size: int, fit: bool, render_scale = 1, zoom = 1.0, pan = (0, 0)) -> Image.Image:
    starts, ends, radii, colors = map(np.concatenate, zip(*objects))
    if not len(starts):
        return Image.new('RGBA', (size, size))
    _, device, pipeline = get_context()
    perspective = fov >= 5
    render_size = size * max(1, min(int(render_scale), 8192 // size))
    points = np.concatenate([starts, ends])
    low, high = points.min(axis=0), points.max(axis=0)
    bounding_radius = float(np.linalg.norm(high - low)) / 2
    camera_distance = (bounding_radius / math.sin(math.radians(fov / 2)) if perspective else bounding_radius * 2) / zoom
    pitch, yaw = math.radians(max(min(pitch, 89.999), -89.999)), math.radians(yaw)
    forward = -np.array([math.sin(yaw) * math.cos(pitch), math.cos(yaw) * math.cos(pitch), math.sin(pitch)])
    right = np.array([-math.cos(yaw), math.sin(yaw), 0.0])
    up = np.cross(right, forward)
    camera_axes = np.stack([right, up, forward], axis=1)
    camera_position = (low + high) / 2 + (right * pan[0] + up * pan[1]) * bounding_radius / zoom - forward * camera_distance

    focal_length = render_size / 2 / (math.tan(math.radians(fov / 2)) if perspective else bounding_radius / zoom)
    center_x = center_y = render_size / 2
    if fit:
        x, y, depth = ((points - camera_position) @ camera_axes).T
        perspective_scale = 1 / np.maximum(depth, 1e-3) if perspective else np.ones_like(depth)
        x, y = x * perspective_scale, y * perspective_scale
        focal_length = render_size * FIT_FILL_FRACTION / (max(np.ptp(x), np.ptp(y), 1e-9) + 2 * radii.max() * perspective_scale.max())
        center_x, center_y = render_size / 2 - focal_length * (x.min() + x.max()) / 2, render_size / 2 + focal_length * (y.min() + y.max()) / 2

    view = np.block([[camera_axes.T, (-camera_axes.T @ camera_position)[:, None]], [np.zeros(3), 1]])
    depth_reach = (bounding_radius + radii.max()) * 1.05
    near = max(camera_distance - depth_reach, 1e-3 * max(camera_distance, 1.0)) if perspective else camera_distance - depth_reach
    camera = np.array([*view.T.ravel(), center_x, center_y, focal_length, perspective, render_size, render_size, near, camera_distance + depth_reach], np.float32)
    instances = np.column_stack([starts, radii, ends, np.zeros(len(starts))]).astype(np.float32)
    instances[:, 7] = np.column_stack([colors, np.zeros(len(starts), np.uint8)]).view(np.float32).ravel()

    bind_group = device.create_bind_group(layout=pipeline.get_bind_group_layout(0), entries=[{'binding': 0, 'resource': {'buffer': device.create_buffer_with_data(data=camera, usage=wgpu.BufferUsage.UNIFORM)}}])
    texture = lambda texture_format, usage: device.create_texture(size=(render_size, render_size, 1), format=texture_format, usage=usage)
    color_texture = texture('rgba8unorm', wgpu.TextureUsage.RENDER_ATTACHMENT | wgpu.TextureUsage.COPY_SRC)
    encoder = device.create_command_encoder()
    render_pass = encoder.begin_render_pass(color_attachments=[{'view': color_texture.create_view(), 'clear_value': (0, 0, 0, 0), 'load_op': 'clear', 'store_op': 'store'}],
        depth_stencil_attachment={'view': texture('depth32float', wgpu.TextureUsage.RENDER_ATTACHMENT).create_view(), 'depth_clear_value': 1.0, 'depth_load_op': 'clear', 'depth_store_op': 'store'})
    render_pass.set_pipeline(pipeline)
    render_pass.set_bind_group(0, bind_group)
    render_pass.set_vertex_buffer(0, device.create_buffer_with_data(data=instances, usage=wgpu.BufferUsage.VERTEX))
    render_pass.draw(6, len(starts))
    render_pass.end()
    device.queue.submit([encoder.finish()])
    premultiplied_rgba = device.queue.read_texture({'texture': color_texture}, {'bytes_per_row': render_size * 4, 'rows_per_image': render_size}, (render_size, render_size, 1))
    return Image.frombytes('RGBa', (render_size, render_size), bytes(premultiplied_rgba)).resize((size, size), Image.Resampling.BOX).convert('RGBA')
