from GcodeTools.gcode_types import *
from GcodeTools.gcode import Gcode
from GcodeTools.gcode_tools import Tools
import numpy as np
from PIL import Image
import io
from itertools import product
from GcodeTools.Thumbnails import gpu_renderer

class Thumbnails:

    MOVE_TYPE_COLORS = {
        Static.INTERNAL_PERIMETER : [255, 255, 0],
        Static.EXTERNAL_PERIMETER : [255, 55, 0],
        Static.SKIRT : [0, 31, 7],
        Static.SOLID_INFILL : [63, 0, 127],
        Static.SPARSE_INFILL : [127, 0, 0],
        Static.BRIDGE : [0, 127, 255],
        Static.TOP_SOLID_INFILL : [192, 0, 0],
        Static.OVERHANG_PERIMETER : [0, 0, 255],
        Static.SUPPORT : [0, 255, 0],
    }

    @staticmethod
    def generate_thumbnail(gcode: Gcode, *, e_scale = 1, color: tuple[int, int, int]|None = None, yaw = 45, pitch = 45, fov = 45, resolution = 500, render_scale = 1, fit_in_viewport = True, draw_bounding_box = False) -> Image.Image:
        objects = [Thumbnails._create_gcode_object(gcode, e_scale, color)]
        if draw_bounding_box:
            objects.append(Thumbnails._create_bounding_box_object(*Tools.get_bounding_box(gcode)))
        return gpu_renderer.render(objects, yaw=yaw, pitch=pitch, fov=fov, size=resolution, fit=fit_in_viewport, render_scale=render_scale)


    @staticmethod
    def backend_info() -> dict:
        info = gpu_renderer.get_context()[0].info
        return {'adapter': info['device'], 'type': info['adapter_type'], 'api': info['backend_type']}


    @staticmethod
    def interactive(gcode: Gcode = None, gcodes: list[Gcode]|None = None, e_scale = 1, color_moves = False):
        import tkinter as tk
        gcodes = gcodes or [gcode]
        colors = [(255,0,0),(255,255,0),(0,255,0),(0,255,255),(0,0,255),(255,0,255)]
        objects = [Thumbnails._create_gcode_object(g, e_scale, None if color_moves else colors[idx % len(colors)]) for idx, g in enumerate(gcodes)]
        bounding_box = Tools.get_bounding_box(gcodes[0])
        if len(gcodes) < 2:
            objects.append(Thumbnails._create_bounding_box_object(*bounding_box))
        objects.append(Thumbnails._draw_origin(float(bounding_box[1])))
        view = {'yaw': 45.0, 'pitch': 45.0, 'zoom': 1.0, 'pan': np.zeros(2)}
        LEFT_BUTTON_HELD, RIGHT_BUTTON_HELD = 0x100, 0x400
        mouse, pending = (0, 0), None
        root = tk.Tk()
        root.title('GcodeTools')
        canvas = tk.Canvas(root, width=700, height=700, bg='#2b2b2b', highlightthickness=0)
        canvas.pack(fill='both', expand=True)
        photo = tk.PhotoImage(master=root)
        item = canvas.create_image(0, 0, image=photo)

        def draw():
            nonlocal pending
            pending = None
            size = max(min(canvas.winfo_width(), canvas.winfo_height()), 64)
            frame = gpu_renderer.render(objects, fov=45, size=size, fit=False, **view)
            image = Image.new('RGB', frame.size, (43, 43, 43))
            image.paste(frame, mask=frame)
            photo.configure(data=b'P6 %d %d 255\n' % image.size + image.tobytes(), format='PPM')
            canvas.coords(item, canvas.winfo_width() // 2, canvas.winfo_height() // 2)

        def schedule_redraw(*_):
            nonlocal pending
            pending = pending or root.after_idle(draw)

        def move(e):
            nonlocal mouse
            dx, dy = e.x - mouse[0], e.y - mouse[1]
            mouse = (e.x, e.y)
            if e.state & LEFT_BUTTON_HELD:
                view['yaw'] += dx * 0.5
                view['pitch'] = max(min(view['pitch'] + dy * 0.5, 89.9), -89.9)
            elif e.state & RIGHT_BUTTON_HELD:
                view['pan'] += np.array([-dx, dy]) / 350
            else: return
            schedule_redraw()

        def wheel(e):
            view['zoom'] *= 1.1 if e.num == 4 or e.delta > 0 else 1 / 1.1
            schedule_redraw()

        for event, handler in {'<ButtonPress>': move, '<Motion>': move, '<MouseWheel>': wheel, '<Button-4>': wheel, '<Button-5>': wheel, '<Configure>': schedule_redraw}.items():
            canvas.bind(event, handler)
        root.mainloop()


    @staticmethod
    def _draw_origin(length: float):
        return np.zeros((3, 3)), np.eye(3) * length, np.full(3, max(0.1, length / 1000)), np.eye(3, dtype=np.uint8) * 255


    @staticmethod
    def _create_gcode_object(gcode: Gcode, e_scale = 1, color: tuple[int, int, int]|None = None):
        columns = gcode._as_columns()
        extruding = np.flatnonzero(columns.E[1:] > 0) + 1
        points = np.stack([columns.X, columns.Y, columns.Z], axis=1).astype(np.float32)
        move_types = columns.move_type[extruding]
        colors = np.empty((len(extruding), 3), np.uint8)
        for move_type in set(move_types.tolist()):
            colors[move_types == move_type] = color or Thumbnails.MOVE_TYPE_COLORS.get(move_type, [127, 127, 127])
        radius = np.where(move_types == Static.NO_OBJECT, 0.01, 0.4) * e_scale
        return points[extruding - 1], points[extruding], radius, colors


    @staticmethod
    def _create_bounding_box_object(min: Vector, max: Vector):
        corners = np.array(list(product((min.X, max.X), (min.Y, max.Y), (min.Z, max.Z))))
        edges = np.array([(corner, corner | axis_bit) for axis_bit in (1, 2, 4) for corner in range(8) if not corner & axis_bit])
        return corners[edges[:, 0]], corners[edges[:, 1]], np.full(12, 0.25), np.tile(np.uint8([255, 0, 0]), (12, 1))


    @staticmethod
    def write_image_thumbnail(gcode: Gcode, image: Image.Image):
        img_data = io.BytesIO()
        image.save(img_data, 'webp', optimize = True, quality = 70)
        w, h = image.size
        return Tools.write_thumbnail(gcode, img_data.getvalue(), w, h)


    @staticmethod
    def set_thumbnail(gcode: Gcode, image: Image.Image):
        """
        Replaces thumbnails with a selected image. Adds a small 48x48 thumbnail.
        """
        gcode = Tools.remove_thumbnails(gcode)
        gcode = Thumbnails.write_image_thumbnail(gcode, image)
        gcode = Thumbnails.write_image_thumbnail(gcode, image.resize((48, 48)))
        return gcode
