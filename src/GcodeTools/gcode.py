from GcodeTools.gcode_types import *
from operator import attrgetter
from types import SimpleNamespace
import numpy as np


COLUMNS = [*'XYZEF', *Block.__slots__[:-1]]
DTYPES = dict.fromkeys('XYZEF', float) | {'emit_command': bool, 'object': np.int64, 'layer': np.int64}
block_row = attrgetter(*[f'position.{axis}' for axis in 'XYZEF'], *Block.__slots__[:-1])


def to_arrays(rows: list[tuple], names = COLUMNS) -> dict[str, np.ndarray]:
    arrays = {name: np.array(v, DTYPES.get(name, object)) for name, v in zip(names, zip(*rows) if rows else [()] * len(names))}
    for axis in arrays.keys() & set('XYZEF'): arrays[axis][np.isnan(arrays[axis])] = 0
    return arrays


class BlockColumns(SimpleNamespace):
    def __len__(self):
        return len(self.X)

    def blocks(self):
        for x, y, z, e, f, command, emit, *rest in zip(*(getattr(self, name).tolist() for name in COLUMNS)):
            yield Block(command, emit, Vector(x, y, z, e, f), *rest)

    def replace(self, **columns):
        return BlockColumns(**vars(self) | columns)

    def take(self, sel):
        return BlockColumns(**{name: array[sel] for name, array in vars(self).items()})


class Gcode(list[Block]):
    _columns: BlockColumns|None = None
    
    def __init__(self, filename = None, *, gcode_str = None, config = None, block = Block(), progress_callback: typing.Callable|None = None):
        """
        Initializes a `Gcode` object.

        Args:
            filename: `str` - Path to a G-code file to load
            gcode_str: `str` - A string containing G-code to parse
            config: `Config` - Printer configuration for G-code
            block: `Block` - initial printer state
            progress_callback: `Callable(current: int, total: int)`
        """
        self.config = config or Config()
        self.header = ''
        self.footer = ''
        self.objects: list[str] = []
        super().__init__()
        if filename:
            with open(filename, 'r') as f:
                self = self.__get_parser__().generate_moves(self, f.read(), block, progress_callback)
            self.__fill_meta__()
        elif gcode_str:
            self = self.__get_parser__().generate_moves(self, gcode_str, block, progress_callback)
            self.__fill_meta__()


    def _create_blocks(self):
        if self._columns is not None:
            columns, self._columns = self._columns, None
            list.extend(self, columns.blocks())
        return self


    def _as_columns(self) -> BlockColumns:
        return self._columns if self._columns is not None else BlockColumns(**to_arrays(list(map(block_row, list.__iter__(self)))))


    def _commands(self) -> list[str]:
        return self._columns.command.tolist() if self._columns is not None else [block.command for block in self]


    def __get_parser__(self):
        from GcodeTools.gcode_parser import GcodeParser
        return GcodeParser

    def __get_meta_parser__(self):
        from GcodeTools.gcode_parser import MetaParser
        return MetaParser


    def __fill_meta__(self):
        self.__get_meta_parser__().fill_meta(self)


    def write_str(self, verbose = False, progress_callback: typing.Callable|None = None):
        """
        Write G-Code as a string
        
        Args:
            gcode: `Gcode`
            verbose: `bool` - include Block's metadata for each line. Warning: takes up much more time and space
            progress_callback: `Callable(current: int, total: int)`
        Returns:
            str
        """
        return self.__get_parser__().write_str(self, verbose, progress_callback)

    def write_file(self, filename: str, verbose = False, progress_callback: typing.Callable|None = None):
        """
        Write G-Code as a string into a file
        
        Args:
            gcode: `Gcode`
            filename: `str` of output path
            verbose: `bool` - include Block's metadata for each line. Warning: takes up much more time and space
            progress_callback: `Callable(current: int, total: int)`
        """
        return self.__get_parser__().write_file(self, filename, verbose, progress_callback)


    def new(self, columns: BlockColumns|None = None, keep_header: bool = True):
        """
        Create an empty G-code list with self's config; `keep_header` copies header and footer
        """
        new = Gcode()
        new.config = self.config
        new.objects = self.objects
        if keep_header: new.header, new.footer = self.header, self.footer
        new._columns = columns
        return new


    def __add_block__(self, block: Block, index: int):
        """The same as `Gcode.insert()`"""

        self._create_blocks()
        idx = index if index < len(self) else -1
        block_obj = block.copy()
        if idx == -1:
            super().append(block_obj)
        else:
            super().insert(index, block_obj)


    def __add_str__(self, gcode: str, index: int = -1, block:Block|None=None, compile = False):
        """
        The same as `Gcode.insert()`
        
        For advanced use - `Block` can be build from its params

        Args:
            gcode: `str`
            index: `int`
                Default index = `-1` => append to the end of `Gcode`
            block: `Block`
            compile: `bool` - compile `Block` using `CoordSystem` and `GcodeParser` instead of only putting command into a block.
                - compilation doesn't propagate forward, i.e. putting `M106` only affects newly created `Block`.
        """
        
        self._create_blocks()
        insert_at = len(self) if index == -1 else slice(index).indices(len(self))[1]
        if block is None:
            new = self[insert_at - 1].copy() if insert_at else Block()
            new.position.E = 0
            new.e_wait = new.bed_wait = 0
        else:
            new = block.copy()
        new.command = gcode
        
        if compile:
            parser = self.__get_parser__()
            blocks = [data.block for data in parser._parse_line(parser.ParserData(CoordSystem(position=new.position.copy()), new), self.config)]
        else:
            new.emit_command = True
            blocks = [new]
        
        for offset, new_block in enumerate(blocks):
            super().insert(insert_at + offset, new_block)


    def __getitem__(self, key):
        """Returns a shallow copy of `Gcode` or `Block`"""
        if not isinstance(key, slice): return list.__getitem__(self._create_blocks(), key)
        new_gcode = self.new(None if self._columns is None else self._columns.take(key))
        list.extend(new_gcode, list.__getitem__(self, key))
        return new_gcode


    def __len__(self):
        return len(self._columns) if self._columns is not None else super().__len__()


    def __add__(self, other):
        new_gcode = self.new()
        new_gcode.extend(self)
        new_gcode.extend(other)
        return new_gcode


    def insert(self, index: int, value: Block|str):
        if type(value) == str:
            self.__add_str__(value, index)
        else:
            self.__add_block__(value, index)


    def append(self, value: Block|str):
        self.insert(-1, value)


    def extend(self, iterable: typing.Iterable[Block|str]):
        for item in iterable:
            self.append(item)


    def copy(self):
        gcode = self.new(self._columns)
        if self._columns is None: list.extend(gcode, [block.copy() for block in self])
        return gcode


    @property
    def layers(self) -> list['Gcode']:
        """
        Returns a list of Gcode, each representing a layer in the original Gcode.
        
        Returns:
            list[Gcode]: List of Gcode, one for each layer
        """
        
        columns = self._as_columns()
        return [self.new(columns.take(np.flatnonzero(columns.layer == i))) for i in np.unique(columns.layer)]



    def _lines(self, verbose = False) -> list[str]:
        columns = self._as_columns()
        n = len(columns)
        previous = lambda column, first: np.concatenate([[first], column])[:-1]
        changed_to_value = lambda column: (column != previous(column, None)) & np.not_equal(column, None)

        def fill(mask, values):
            out = np.full(n, '', object)
            out[mask] = values
            return out

        text = lambda column, mask, template: fill(mask, [template.format(value) for value in column[mask].tolist()])

        def coordinate(axis):
            column = getattr(columns, axis)
            mask = column != (0 if axis == 'E' else previous(column, 0.0))
            unique_bits, inverse = np.unique(column[mask].view(np.int64), return_inverse=True)
            return fill(mask, np.array([f' {axis}{value:.{self.config.precision}f}'.rstrip('0').rstrip('.') for value in unique_bits.view(np.float64).tolist()], object)[inverse])

        exclude = '' if self.config.enable_exclude_object else ';'
        types = np.array([Static.MOVE_TYPES.get(t, Static.MOVE_TYPES[-1]) for t in columns.move_type.tolist()], object)

        layer_changed = columns.layer != previous(columns.layer, 0)
        type_changed = columns.move_type != previous(columns.move_type, None)
        object_names = np.array([self.objects[i] if 0 <= i < len(self.objects) else i for i in columns.object.tolist()], object)
        previous_object = previous(columns.object, -1)
        object_changed = columns.object != previous_object
        e_wait = columns.e_wait.astype(bool) & np.not_equal(columns.e_temp, None)
        bed_wait = columns.bed_wait.astype(bool) & np.not_equal(columns.bed_temp, None)
        emitted = np.flatnonzero(columns.emit_command)
        is_homing = np.zeros(n, bool)
        is_homing[emitted] = [(command or '').split(';')[0].split()[:1] == [Static.HOME] for command in columns.command[emitted].tolist()]
        move_words = sum(map(coordinate, 'YZEF'), coordinate('X'))
        out = (text(columns.layer, layer_changed, ';LAYER_CHANGE\n')
            + text(types, type_changed, ';TYPE:{0}\n')
            + text(previous(object_names, ''), object_changed & (previous_object > -1), exclude + 'EXCLUDE_OBJECT_END NAME={0}\n')
            + text(object_names, object_changed & (columns.object > -1), exclude + 'EXCLUDE_OBJECT_START NAME={0}\n')
            + text(columns.e_temp, changed_to_value(columns.e_temp) & ~e_wait, Static.E_TEMP_DESC + '\n')
            + text(columns.bed_temp, changed_to_value(columns.bed_temp) & ~bed_wait, Static.BED_TEMP_DESC + '\n')
            + text(columns.e_temp, e_wait, Static.E_TEMP_WAIT_DESC + '\n')
            + text(columns.bed_temp, bed_wait, Static.BED_TEMP_WAIT_DESC + '\n')
            + text(columns.fan, changed_to_value(columns.fan), Static.FAN_SPEED_DESC + '\n')
            + text(columns.T, changed_to_value(columns.T), Static.TOOL_CHANGE_DESC + '\n')
            + np.where((move_words != '') & ~is_homing, 'G1' + move_words + '\n', ''))

        at_origin = ~np.any([getattr(columns, axis) for axis in 'XYZEF'], axis=0)
        out = np.where(previous(at_origin, True) & ~at_origin, Static.HOME_DESC + '\n' + out, out)
        out += text(columns.command, columns.emit_command & columns.command.astype(bool), '{0}\n')

        if verbose:
            written = np.flatnonzero(out != '')
            blocks = columns.take(written).blocks() if self._columns is not None else map(super().__getitem__, written.tolist())
            for i, block in zip(written, blocks):
                out[i] += '; ' + remove_chars(json.dumps({name: getattr(block, name) for name in Block.__slots__}, default=Vector.to_dict), '{} \"').replace(",", " ") + '\n'
        return out.tolist()


for _name in "__iter__ __setitem__ __delitem__ __contains__ __reversed__ __eq__ __ne__ __repr__ __iadd__ __imul__ __mul__ __rmul__ index count pop remove reverse sort clear".split():
    setattr(Gcode, _name, lambda self, *args, _method = getattr(list, _name), **kwargs: _method(self._create_blocks(), *args, **kwargs))
