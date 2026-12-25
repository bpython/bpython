import functools
import itertools
import logging
import operator
from collections.abc import Callable, Sequence
from typing import TypeVar

from curtsies import FmtStr, FSArray, fmtstr, fsarray
from curtsies.fmtfuncs import bold
from curtsies.formatstring import linesplit, remove_ansi

from ..config import Config
from ..inspection import FuncProps
from .parse import func_for_letter

T = TypeVar("T")


logger = logging.getLogger(__name__)

# All paint functions should
# * return an array of the width they were asked for
# * return an array not taller than the height they were asked for


def display_linize(
    msg: str | FmtStr, columns: int, blank_line: bool = False
) -> list[FmtStr]:
    """Returns lines obtained by splitting msg over multiple lines.

    Warning: if msg is empty, returns an empty list of lines"""
    if not msg:
        return [fmtstr("")] if blank_line else []
    msg = fmtstr(msg)
    try:
        display_lines = list(msg.width_aware_splitlines(columns))
    # use old method if wcwidth can't determine width of msg
    except ValueError:
        # Strip ANSI escape codes before calculating width to ensure
        # correct line splitting (visible width vs raw string length)
        clean_msg = remove_ansi(msg.s)
        display_lines = [
            msg[start:end]
            for start, end in zip(
                range(0, len(clean_msg), columns),
                range(columns, len(clean_msg) + columns, columns),
            )
        ]
    return display_lines


def _array_from_display_rows(lines: list[FmtStr], columns: int) -> FSArray:
    if all(len(line) <= columns for line in lines):
        return fsarray(lines, width=columns)

    # Keep code points that share a cell and fill the remaining terminal cells.
    array = FSArray(len(lines), columns)
    array.rows[:] = [
        line if len(line) <= columns else line + " " * (columns - line.width)
        for line in lines
    ]
    return array


def copy_display_rows(
    array: FSArray, start: int, content: FSArray, column: int = 0
) -> None:
    stop = start + content.height
    right_column = column + content.width
    if all(len(line) <= array.width for line in content) and all(
        len(line) <= array.width for line in array.rows[start:stop]
    ):
        array[start:stop, column:right_column] = content
        return

    array.rows.extend(fmtstr("") for _ in range(stop - array.height))
    for index, line in enumerate(content, start):
        previous = array.rows[index]
        if len(previous) <= array.width and len(line) <= array.width:
            array[index : index + 1, column:right_column] = [line]
            continue

        if column == 0 and right_column == array.width:
            array.rows[index] = line
            continue

        prefix = previous.width_aware_slice(slice(0, column))
        suffix = previous.width_aware_slice(slice(right_column, array.width))
        if line.width > content.width:
            line = line.width_aware_slice(slice(0, content.width))
        left_padding = " " * (column - prefix.width)
        right_padding = " " * (content.width - line.width) if suffix else ""
        array.rows[index] = prefix + left_padding + line + right_padding + suffix


def paint_history(
    rows: int, columns: int, display_lines: Sequence[str | FmtStr]
) -> FSArray:
    lines = []
    for r, line in zip(range(rows), display_lines[-rows:]):
        display_line = fmtstr(line)
        try:
            if display_line.width > columns:
                display_line = display_line.width_aware_slice(slice(0, columns))
        except ValueError:
            display_line = display_line[:columns]
        lines.append(display_line)
    result = _array_from_display_rows(lines, columns)
    assert result.shape[0] <= rows, repr(result.shape) + " " + repr(rows)
    assert result.shape[1] <= columns, repr(result.shape) + " " + repr(columns)
    return result


def paint_current_line(
    rows: int, columns: int, current_display_line: str | FmtStr
) -> FSArray:
    lines = display_linize(current_display_line, columns, True)
    return _array_from_display_rows(lines, columns)


def paginate(
    rows: int, matches: list[T], current: T | None, words_wide: int
) -> list[T]:
    if current not in matches:
        current = matches[0]
    per_page = rows * words_wide
    current_page = matches.index(current) // per_page
    return matches[per_page * current_page : per_page * (current_page + 1)]


def matches_lines(
    rows: int,
    columns: int,
    matches: list[str],
    current: str | None,
    config: Config,
    match_format: Callable[[str], str],
) -> list[FmtStr]:
    highlight_color = func_for_letter(config.color_scheme["operator"].lower())

    if not matches:
        return []
    color = func_for_letter(config.color_scheme["main"])
    max_match_width = max(len(m) for m in matches)
    words_wide = max(1, (columns - 1) // (max_match_width + 1))
    matches = [match_format(m) for m in matches]
    if current:
        current = match_format(current)

    matches = paginate(rows, matches, current, words_wide)

    result = [
        fmtstr(" ").join(
            (
                color(m.ljust(max_match_width))
                if m != current
                else highlight_color(m.ljust(max_match_width))
            )
            for m in matches[i : i + words_wide]
        )
        for i in range(0, len(matches), words_wide)
    ]

    logger.debug(f"match: {current!r}")
    logger.debug(f"matches_lines: {result!r}")
    return result


def formatted_argspec(
    funcprops: FuncProps,
    arg_pos: str | int | None,
    columns: int,
    config: Config,
) -> list[FmtStr]:
    # Pretty directly taken from bpython.cli
    func = funcprops.func
    args = funcprops.argspec.args
    kwargs = funcprops.argspec.defaults
    _args = funcprops.argspec.varargs
    _kwargs = funcprops.argspec.varkwargs
    is_bound_method = funcprops.is_bound_method
    kwonly = funcprops.argspec.kwonly
    kwonly_defaults = funcprops.argspec.kwonly_defaults or {}

    arg_color = func_for_letter(config.color_scheme["name"])
    func_color = func_for_letter(config.color_scheme["name"].swapcase())
    punctuation_color = func_for_letter(config.color_scheme["punctuation"])
    token_color = func_for_letter(config.color_scheme["token"])
    bolds = {
        token_color: lambda x: bold(token_color(x)),
        arg_color: lambda x: bold(arg_color(x)),
    }

    s = func_color(func) + arg_color(": (")

    if is_bound_method and isinstance(arg_pos, int):
        # TODO what values could this have?
        arg_pos += 1

    for i, arg in enumerate(args):
        kw = None
        if kwargs and i >= len(args) - len(kwargs):
            kw = str(kwargs[i - (len(args) - len(kwargs))])
        color = token_color if arg_pos in (i, arg) else arg_color
        if i == arg_pos or arg == arg_pos:
            color = bolds[color]

        s += color(arg)

        if kw is not None:
            s += punctuation_color("=")
            s += token_color(kw)

        if i != len(args) - 1:
            s += punctuation_color(", ")

    if _args:
        if args:
            s += punctuation_color(", ")
        s += token_color(f"*{_args}")

    if kwonly:
        if not _args:
            if args:
                s += punctuation_color(", ")
            s += punctuation_color("*")
        marker = object()
        for arg in kwonly:
            s += punctuation_color(", ")
            color = token_color
            if arg_pos:
                color = bolds[color]
            s += color(arg)
            default = kwonly_defaults.get(arg, marker)
            if default is not marker:
                s += punctuation_color("=")
                s += token_color(repr(default))

    if _kwargs:
        if args or _args or kwonly:
            s += punctuation_color(", ")
        s += token_color(f"**{_kwargs}")
    s += punctuation_color(")")

    return linesplit(s, columns)


def formatted_docstring(
    docstring: str | bytes | None, columns: int, config: Config
) -> list[FmtStr]:
    if isinstance(docstring, bytes):
        docstring = docstring.decode("utf8")
    elif isinstance(docstring, str):
        pass
    else:
        # TODO: fail properly here and catch possible exceptions in callers.
        return []
    color = func_for_letter(config.color_scheme["comment"])
    return functools.reduce(
        operator.iadd,
        (
            [
                color(x)
                for x in (display_linize(line, columns) if line else [fmtstr("")])
            ]
            for line in docstring.split("\n")
        ),
        [],
    )


def paint_infobox(
    rows: int,
    columns: int,
    matches: list[str],
    funcprops: FuncProps | None,
    arg_pos: str | int | None,
    match: str | None,
    docstring: str | bytes | None,
    config: Config,
    match_format: Callable[[str], str] | None,
) -> FSArray:
    """Returns painted completions, funcprops, match, docstring etc."""
    if not (rows and columns):
        return FSArray(0, 0)
    width = columns - 4
    from_argspec = (
        formatted_argspec(funcprops, arg_pos, width, config) if funcprops else []
    )
    from_doc = formatted_docstring(docstring, width, config) if docstring else []
    from_matches = (
        matches_lines(
            max(1, rows - len(from_argspec) - 2),
            width,
            matches,
            match,
            config,
            match_format or (lambda match: match),
        )
        if matches
        else []
    )

    lines = from_argspec + from_matches + from_doc

    def add_border(line: FmtStr) -> FmtStr:
        """Add colored borders left and right to a line."""
        new_line = border_color(config.left_border + " ")
        new_line += line.ljust(width)[:width]
        new_line += border_color(" " + config.right_border)
        return new_line

    border_color = func_for_letter(config.color_scheme["main"])

    top_line = border_color(
        config.left_top_corner
        + config.top_border * (width + 2)
        + config.right_top_corner
    )
    bottom_line = border_color(
        config.left_bottom_corner
        + config.bottom_border * (width + 2)
        + config.right_bottom_corner
    )

    output_lines = list(
        itertools.chain((top_line,), map(add_border, lines), (bottom_line,))
    )
    r = fsarray(
        output_lines[: min(rows - 1, len(output_lines) - 1)] + output_lines[-1:]
    )
    return r


def paint_last_events(
    rows: int, columns: int, names: Sequence[str], config: Config
) -> FSArray:
    if not names:
        return fsarray([])
    width = min(max(len(name) for name in names), columns - 2)
    output_lines = []
    output_lines.append(
        config.left_top_corner + config.top_border * width + config.right_top_corner
    )
    for name in reversed(names[max(0, len(names) - (rows - 2)) :]):
        output_lines.append(
            config.left_border + name[:width].center(width) + config.right_border
        )
    output_lines.append(
        config.left_bottom_corner
        + config.bottom_border * width
        + config.right_bottom_corner
    )
    return fsarray(output_lines)


def paint_statusbar(
    rows: int, columns: int, msg: str | FmtStr, config: Config
) -> FSArray:
    func = func_for_letter(config.color_scheme["main"])
    return fsarray([func(msg.ljust(columns))[:columns]])
