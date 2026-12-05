import json
from GcodeTools.gcode_types import *
from GcodeTools.gcode import Gcode
import base64
import textwrap
import os
from GcodeTools.gcode_parser import MetaParser
import numpy as np


class Tools:


    @staticmethod
    def get_slicer_name(gcode: Gcode) -> tuple[str, str]:
        """
        Get (`slicer_name`, `slicer_version`)
        """
        for line in gcode[:20]:
            cmd = line.command
            if 'bambustudio' in cmd.lower():
                slicer = 'BambuStudio'
                version = cmd.split('BambuStudio')[1].strip()
                return (slicer, version)
            if 'generated' in cmd.lower():
                line = cmd.split('by')[-1].split('with')[-1].replace('Version', '').replace('(R)', '').split()
                if len(line) < 2: continue
                slicer = line[0]
                version = line[1]
                return (slicer, version)
        return ('', '')


    @staticmethod
    def read_config(gcode: Gcode):
        """
        Read slicer's config from `Gcode`
        """
        metadata = {}
        commands = gcode._commands()
        start_id = min(MetaParser.find_keywords(commands, [MetaParser.CONFIG_START])[0], default=-1)
        if start_id == -1: return None
        end_id = next((i for i in range(start_id, len(commands)) if any(end.command.search(commands[i]) for end in MetaParser.CONFIG_END)), -1)
        if end_id - start_id > 1000: return None
        
        for line in commands[start_id + 1 : end_id]:
            delimeter = line.find('=')
            if delimeter < 0: delimeter = line.find(',')
            key = line[1:delimeter].strip()
            value = line[delimeter + 1:].strip()
            metadata[key] = value
        
        return metadata


    @staticmethod
    def generate_config_files(gcode: Gcode, path: str|None = None):
        """
        Generate configuration file(s) for slicer which generated the gcode.

        Args:
            path: `str|None` - path to which write config files. Leave empty to not write files.
        Returns:
            {`filename`, `contents`}
        """
        slicer, version = Tools.get_slicer_name(gcode)
        config = Tools.read_config(gcode)
        if config is None: return {}
        output_files = {}
        if slicer.lower() in ['cura']:
            print(f'{slicer.lower()} doesn\'t generate configuration')
            return {}
        elif slicer.lower() in ['orcaslicer', 'bambustudio']:
            machine = config.copy()
            process = config.copy()
            filament = {}

            filament_fields = ['filament', 'fan_', 'temp', 'nozzle', 'slow', 'air_']
            for key in config.keys():
                if any(field in key for field in filament_fields):
                    filament[key] = config[key]

            try:
                inherit_groups = [g.replace('"', '') for g in config['inherits_group'].split(';')]
                if inherit_groups[0]:
                    process['inherits'] = inherit_groups[0]
                if len(inherit_groups) > 1 and inherit_groups[1]:
                    filament['inherits'] = inherit_groups[1]
                if len(inherit_groups) > 2 and inherit_groups[2]:
                    machine['inherits'] = inherit_groups[2]
                    process['compatible_printers'] = [inherit_groups[2]]
                    filament['compatible_printers'] = [inherit_groups[2]]
            except KeyError:
                pass

            filament['from'] = 'User'
            filament['type'] = 'filament'
            filament['is_custom_defined'] = '0'
            filament['version'] = version
            filament['name'] = config['filament_settings_id']

            machine['from'] = 'User'
            machine['type'] = 'machine'
            machine['is_custom_defined'] = '0'
            machine['version'] = version
            machine['name'] = config['printer_settings_id']

            process['from'] = 'User'
            process['type'] = 'process'
            process['is_custom_defined'] = '0'
            process['version'] = version
            process['name'] = config['print_settings_id']

            output_files = {
                'filament.json': json.dumps(filament, indent=4),
                'machine.json': json.dumps(machine, indent=4),
                'process.json': json.dumps(process, indent=4)
            }

        else:
            if slicer.lower() not in ['prusaslicer', 'slic3r', 'superslicer']:
                print('Unsupported slicer: trying generating slic3r config')
            output = ''
            for key in config.keys():
                output += key + f' = {config[key]}\n'
            output_files = {'config.ini': output}

        if path:
            os.makedirs(path, exist_ok=True)
            for key in output_files.keys():
                with open(os.path.join(path, key), 'w') as f:
                    f.write(output_files[key])
        return output_files


    @staticmethod
    def split(gcode: Gcode) -> tuple[Gcode, Gcode, Gcode, dict[Gcode]]:
        """
        Splits `Gcode` into:
            start_gcode, object_gcode, end_gcode, where object_gcode is everything between start and end gcodes
            objects: `dict` of individual objects' `Gcode`s
        
        
        Returns:
            `tuple`: (`start_gcode`: Gcode, `end_gcode`: Gcode, `object_gcode`: Gcode, `objects`: dict[Gcode])
        """
        columns = gcode._as_columns()
        subset = lambda selection: gcode.new(columns.take(selection))
        is_start, is_end = columns.move_type == Static.PRINT_START, columns.move_type == Static.PRINT_END
        objects = {gcode.objects[i] if i >= 0 else None: subset(columns.object == i) for i in dict.fromkeys(columns.object.tolist())}
        return (subset(is_start), subset(is_end), subset(~(is_start | is_end)), objects)


    @staticmethod
    def trim(gcode: Gcode):
        """
        Trims G-code from every command that's not handled by GcodeTools
        
        Warning: some commands that aren't handled, may be important for the G-code!
        """
        columns = gcode._as_columns()
        moved = np.any([np.diff(getattr(columns, axis)) != 0 for axis in 'XYZEF'], axis=0)
        new = columns.take(np.flatnonzero(moved) + 1)
        return gcode.new(new.replace(emit_command=np.zeros(len(new), bool), command=np.full(len(new), '', object)))


    @staticmethod
    def set_flowrate(gcode: Gcode, flowrate: float, index = None, force_extrusion = False) -> Gcode:
        """
        Sets flowrate (mm in E over mm in XYZ)
        
        Args:
            flowrate: `float` - desired flowrate
            index: `int|None` - which block to affect (default `None` = all of them)
            force_extrusion: `bool` - on `True` forces flowrate even on non-extrusion moves
        """
        columns = gcode._as_columns()
        distance_from_previous = np.sqrt(sum(np.power(np.diff(getattr(columns, axis), prepend=np.nan), np.full(len(columns), 2.0)) for axis in 'XYZ'))
        mask = (distance_from_previous >= gcode.config.step) & ((columns.E > 0) | bool(force_extrusion))
        if index: mask &= np.arange(len(columns)) == index
        return gcode.new(columns.replace(E=np.where(mask, distance_from_previous * flowrate, columns.E)))


    @staticmethod
    def get_flowrate(gcode: Gcode, index = None, filament_offset = 0) -> Gcode:
        """
        Returns flowrate (mm in E over mm in XYZ). Returns None if no XYZ movement
        
        Args:
            index: `int` - which block to read
            filament_offset: `float` - amount of filament already extruding or that's retracted
        """
        
        if index is None: return None
        if index < 0: index += len(gcode)
        if index < 1: return None
        distance = float(gcode[index].position.xyz() - gcode[index - 1].position.xyz())
        if distance < gcode.config.step: return None
        return (gcode[index].position.E - filament_offset) / distance


    @staticmethod
    def _transform(gcode: Gcode, operation) -> Gcode:
        columns = gcode._as_columns()
        return gcode.new(columns.replace(**operation(Vector(columns.X, columns.Y, columns.Z, columns.E, columns.F)).to_dict()))


    @staticmethod
    def translate(gcode: Gcode, vector: Vector) -> Gcode:
        return Tools._transform(gcode, lambda position: position + vector)


    @staticmethod
    def rotate(gcode: Gcode, deg: int) -> Gcode:
        return Tools._transform(gcode, lambda position: position.rotate(deg))


    @staticmethod
    def scale(gcode: Gcode, scale: int|Vector) -> Gcode:
        return Tools._transform(gcode, lambda position: position * scale)


    @staticmethod
    def center(gcode: Gcode) -> Vector:
        """
        Get center of bounding box of gcode
        """
        vec1, vec2 = Tools.get_bounding_box(gcode)
        return (vec1 + vec2) / 2


    @staticmethod
    def get_bounding_box(gcode: Gcode) -> tuple[Vector, Vector]:
        """
        Get bounding box of gcode
        
        Returns:
            `tuple` of (low_corner, high_corner)
        """
        columns = gcode._as_columns()
        return tuple(Vector(*(float(bound(getattr(columns, axis))) for axis in 'XYZ')) for bound in (np.min, np.max))


    @staticmethod
    def center_of_mass(gcode: Gcode) -> Vector:
        """
        Calculate the center of mass of the model
        """
        columns = gcode._as_columns()
        sum_e = np.cumsum(columns.E)
        volume = np.where(sum_e > 0, columns.E + sum_e, 0.0)
        sequential_sum = lambda values: float(np.cumsum(values)[-1]) if len(values) else 0.0
        total_volume = sequential_sum(volume)
        if total_volume < gcode.config.step:
            return Vector()
        
        return Vector(*(sequential_sum(getattr(columns, axis) * volume) / total_volume for axis in 'XYZ'))


    # TODO: regenerate_travels:
    # - ensure clean travel trimming
    # FIXME: correct travel begin/end
    @staticmethod
    def regenerate_travels(gcode: Gcode, move_speed = 0):
        out_gcode = gcode.new()
        past_item = None
        is_first = True
        e_add = 0
        for item in gcode:
            if is_first:
                out_gcode.append(item.copy())
                if item.object != None:
                    is_first = False
                continue
            
            if item.object == None:
                if past_item is None:
                    out_gcode.append('G10; retract')
                past_item = item.copy()
                e_add += past_item.position.E
                past_item.position.E = 0
            else:
                if past_item is not None:
                    if move_speed > 0:
                        past_item.position.F = move_speed
                    out_gcode.append(past_item.copy())
                    past_item.position.E = e_add
                    past_item.e_wait = past_item.bed_wait = 0
                    out_gcode.append(past_item.copy())
                    out_gcode.append('G11; unretract')
                    e_add = 0
                past_item = None
                
                out_gcode.append(item.copy())
        if is_first:
            print('Cannot regenerate travels: no objects present in metadata')
        return out_gcode


    @staticmethod
    def remove_thumbnails(gcode: Gcode) -> Gcode:
        """
        Remove embedded thumbnails from gcode
        """
        commands = gcode._commands()
        keep = np.ones(len(commands), bool)
        inside = False
        for i, command in enumerate(commands):
            if inside or command == '; THUMBNAIL_BLOCK_START':
                keep[i] = False
                inside = command != '; THUMBNAIL_BLOCK_END'
        return gcode.new(gcode._as_columns().take(keep))


    @staticmethod
    def read_thumbnails(gcode: Gcode) -> list[bytes]:
        """
        Get all thumbnails from `Gcode`, ordered as appearing in `Gcode`. For now only `png` format is supported
        
        Example implementation:
        ```
        for idx, thumb in enumerate(Tools.get_thumbnails(gcode)):
            with open(f'thumb{idx}.png', 'wb') as f:
                f.write(thumb)
        ```
        """
        start = -1
        image_text = ''
        images = []
        for idx, i in enumerate(gcode):
            if start > -1:
                if i.command == '; THUMBNAIL_BLOCK_END':
                    start = -1
                    images.append(base64.b64decode(image_text))
                
                text = i.command.removeprefix(';').strip()
                if 'thumbnail end' in text or 'thumbnail begin' in text or len(text) == 0: continue
                image_text += text
            
            if i.command == '; THUMBNAIL_BLOCK_START':
                start = idx
                image_text = ''
        
        return images


    @staticmethod
    def write_thumbnail(gcode: Gcode, data: bytes, width: int, height: int, textwidth = None) -> Gcode:
        """
        Args:
            data: `bytes` - raw png data
            width: `int` - width in pixels
            height: `int` - height in pixels
            textwidth: `int` - custom wrapping width of thumbnail text
                Defaults to 80 below 10kB, otherwise 160
        """
        new = gcode.copy()
        
        THUMB_BLOCK = '\n'\
        '; thumbnail begin {0}x{1} {2}\n'\
        '{3}\n'\
        '; thumbnail end\n'\
        
        text = base64.b64encode(data)
        len_text = len(text)
        if not textwidth: textwidth = 80 if len_text < 10000 else 160
        text = textwrap.indent(textwrap.fill(text.decode('utf-8'), textwidth - 2), '; ')

        thumb = THUMB_BLOCK.format(width, height, len_text, text)
        
        Tools.write_slicer_header(new)
        new.header += thumb
        return new


    @staticmethod
    def write_slicer_header(gcode: Gcode):
        if not gcode.header or 'Slicer' not in gcode.header.splitlines()[0]:
            gcode.header = '; old Moonraker versions required typing PrusaSlicer - on here\n' + gcode.header