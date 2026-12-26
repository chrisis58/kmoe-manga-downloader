"""识别站点的少数内联调用；只做词法切分和括号匹配，不执行脚本。"""

import json
import re
from collections.abc import Iterable, Iterator
from html.parser import HTMLParser
from typing import Optional

_TOKEN = re.compile(
    r"""(?P<skip>\s+|(?://|<!--)[^\r\n\u2028\u2029]*|/\*[\s\S]*?(?:\*/|\Z))
    | "(?:[^"\\\r\n]|\\[\s\S])*" | '(?:[^'\\\r\n]|\\[\s\S])*' | `(?:[^`\\]|\\[\s\S])*`
    | (?P<broken>["'`][^\r\n]*) | [a-zA-Z_$][\w$]* | \+\+ | -- | => | .""",
    re.VERBOSE,
)
_HTML_CLOSE_COMMENT = re.compile(r"-->[^\r\n\u2028\u2029]*")
_LINE_REST = re.compile(r"[^\r\n\u2028\u2029]*")
_REGEX = re.compile(r"/(?:\\[^\r\n\u2028\u2029]|\[(?:\\[^\r\n\u2028\u2029]|[^\]\\\r\n\u2028\u2029])*\]|[^/\\[\r\n\u2028\u2029])+/[A-Za-z]*")
_REGEX_AFTER = frozenset("= ( [ { , ; : ! ? + - * % & | ^ ~ < > => return throw case yield typeof void delete".split())
_CONTROL_HEADS = frozenset({"if", "for", "while", "with", "switch", "catch"})
_GLOBALS = frozenset({"window", "globalThis"})
_LINE_ENDINGS = "\r\n\u2028\u2029"
_UNTERMINATED = "\x00"
_CLOSE = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = frozenset(_CLOSE.values())
_CALLS = {
    "Kmoe": ((".", "book", "("), "Kmoe.book"),
    "disp_divpage": (("(",), "disp_divpage"),
    "disp_divinfo": (("(",), "disp_divinfo"),
}
_MAX_NESTING = 32
_MAX_ARGUMENT_TOKENS = 4096


class _ScriptBoundaries(HTMLParser):
    """只借助 HTMLParser 识别标签，不依赖它如何交付 EOF 正文。"""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=False)
        self._html = html
        self._lines = [0, *(match.end() for match in re.finditer("\n", html))]
        self.open_body = None
        self.closed = []
        self.feed(html)

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.open_body = self._offset() + len(self.get_starttag_text())

    def handle_endtag(self, tag):
        if tag == "script" and self.open_body is not None:
            self.closed.append(self._html[self.open_body : self._offset()])
            self.open_body = None


def script_blocks(html: str) -> tuple[list[str], bool]:
    """返回完整内联脚本和未闭合标记，避免解析器在 EOF 丢掉损坏的尾段。"""
    document = _ScriptBoundaries(html)
    return document.closed, document.open_body is not None


def _starts_line(text: str, position: int) -> bool:
    while position > 0:
        previous = text[position - 1]
        if previous in _LINE_ENDINGS:
            return True
        if not previous.isspace():
            return False
        position -= 1
    return True


def _tokens(text: str) -> Iterator[str]:
    """隔离注释及字面值；只在可起始表达式的位置识别正则，不把除号一律当作正则。"""
    position = 0
    previous = ""
    can_start_regex = True
    parens = []
    while position < len(text):
        if text.startswith("-->", position) and _starts_line(text, position):
            position = _HTML_CLOSE_COMMENT.match(text, position).end()
            continue
        match = _TOKEN.match(text, position)
        end = match.end()
        if match.lastgroup == "skip":
            position = end
            continue
        token = _UNTERMINATED if match.lastgroup == "broken" else match[0]
        if can_start_regex and token == "/":
            pattern = _REGEX.match(text, position)
            if pattern is None:
                # 正则不能跨越裸换行；未闭合的尾段不能贡献调用。
                token, end = _UNTERMINATED, _LINE_REST.match(text, end).end()
            else:
                token, end = "<regex>", pattern.end()
        if token == "(":
            parens.append(previous in _CONTROL_HEADS)
        can_start_regex = parens.pop() if token == ")" and parens else token in _REGEX_AFTER
        yield token
        previous, position = token, end


def _arguments(tokens: tuple[str, ...], first: int) -> tuple[int, Optional[list[tuple[str, ...]]]]:
    expected = [")"]
    args = []
    start = first
    for index in range(first, min(len(tokens), first + _MAX_ARGUMENT_TOKENS)):
        token = tokens[index]
        if token == _UNTERMINATED:
            break
        if token in _CLOSE:
            if len(expected) >= _MAX_NESTING:
                break
            expected.append(_CLOSE[token])
        elif token in _CLOSERS:
            if token != expected.pop():
                break
            if not expected:
                # 空参数列表或末尾逗号均有效；参数间的空洞不是有效调用。
                if start != index:
                    args.append(tokens[start:index])
                return index + 1, args
        elif token == "," and len(expected) == 1:
            if start == index:
                break
            args.append(tokens[start:index])
            start = index + 1
    # 已知调用没有完整边界时，不再从其内部挽救看似独立的调用。
    return len(tokens), None


def calls(text: str, *names: str) -> Iterator[tuple[str, Optional[list[tuple[str, ...]]]]]:
    """返回已知调用及其顶层参数；截断、错配或越界时返回无效参数。"""
    tokens = tuple(_tokens(text))
    index = 0
    while index < len(tokens):
        head = index
        if tokens[index] in _GLOBALS and tokens[index + 1 : index + 2] == (".",):
            head += 2
        target = _CALLS.get(tokens[head]) if head < len(tokens) else None
        if target is not None and (index == 0 or tokens[index - 1] not in {"function", ".", "new"}):
            suffix, name = target
            start = head + 1 + len(suffix)
            if name in names and tokens[head + 1 : start] == suffix:
                index, args = _arguments(tokens, start)
                yield name, args
                continue
        index += 1


def literal(tokens: tuple[str, ...]) -> Optional[str]:
    """仅接受一个普通引号字面量，不把函数、拼接或模板当作字面值。"""
    if len(tokens) == 1 and tokens[0][0] in "\"'":
        return tokens[0][1:-1]
    return None


def _decode_string(raw: str) -> str:
    """仅转换普通引号字符串的常见转义；不接受损坏的转义或孤立代理码。"""

    def escape(match):
        token = match[0]
        if token == '"':
            return r"\""
        if token == r"\'":
            return "'"
        if token.startswith(r"\x"):
            return r"\u00" + token[2:]
        return token

    try:
        text = json.loads('"' + re.sub(r'\\(?:x[\da-fA-F]{2}|.)|"', escape, raw) + '"')
        text.encode("utf-8")
        return text
    except ValueError:
        return ""


def description_markup(scripts: Iterable[str]) -> str:
    """只认唯一的顶层静态赋值；不求值表达式，也不从函数体或分支中猜测结果。"""
    found = None
    for script in scripts:
        if "div_desc_content" not in script:
            continue
        tokens = tuple(_tokens(script))
        expected = []
        for i, token in enumerate(tokens):
            if token in _CLOSE:
                expected.append(_CLOSE[token])
            elif token in _CLOSERS:
                if not expected or expected.pop() != token:
                    return ""
            elif token == _UNTERMINATED or len(expected) > _MAX_NESTING:
                return ""
            if token != "document" or tokens[i + 1 : i + 4] != (".", "getElementById", "("):
                continue
            if literal(tokens[i + 4 : i + 5]) != "div_desc_content" or tokens[i + 5 : i + 8] != (")", ".", "innerHTML"):
                continue
            if found is not None or expected or (i and tokens[i - 1] != ";"):
                return ""
            if tokens[i + 8 : i + 9] != ("=",) or tokens[i + 10 : i + 11] not in ((), (";",)):
                return ""
            found = literal(tokens[i + 9 : i + 10])
            if found is None:
                return ""
        if expected:
            return ""
    return _decode_string(found) if found else ""
