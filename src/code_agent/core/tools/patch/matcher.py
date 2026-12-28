import re
from collections import Counter
from dataclasses import dataclass

from code_agent.core.tools.patch.errors import PatchAmbiguousError, PatchContextError
from code_agent.core.tools.patch.models import Hunk


@dataclass(frozen=True, slots=True)
class SourceLine:
    text: str
    ending: str


class ContextMatcher:
    """按源文件顺序匹配，未修改的行保留原始字节格式。"""

    def find(
        self,
        lines: list[str],
        old_lines: tuple[str, ...],
        start: int = 0,
        *,
        end_of_file: bool = False,
    ) -> int:
        if not old_lines or start < 0:
            raise PatchContextError("Missing context or invalid search position.")
        last = len(lines) - len(old_lines)
        if start > last:
            raise PatchContextError("Not enough remaining lines to match the hunk.")

        # 用换行限定整行匹配。第二次查找从首个命中后的一个字符开始，包含重叠匹配。
        first = last if end_of_file else start
        for relaxed in (False, True):
            if relaxed:
                haystack = "\n".join(line.rstrip(" \t") for line in lines[first:])
                needle = "\n".join(line.rstrip(" \t") for line in old_lines)
            else:
                haystack = "\n".join(lines[first:])
                needle = "\n".join(old_lines)
            haystack = "\n" + haystack + "\n"
            needle = "\n" + needle + "\n"
            pos = haystack.find(needle)
            if pos < 0:
                continue
            index = first + haystack.count("\n", 0, pos)
            other = haystack.find(needle, pos + 1)
            if other >= 0:
                second = first + haystack.count("\n", 0, other)
                raise PatchAmbiguousError(
                    f"Multiple matches at lines {index + 1} and {second + 1}. "
                    "Provide more surrounding context."
                )
            return index

        location = " at end of file" if end_of_file else ""
        raise PatchContextError(
            f"Context not found{location}. Read the file and generate a new patch."
        )

    def apply(self, content: str, hunks: tuple[Hunk, ...]) -> str:
        if not hunks:
            return content
        source = [
            SourceLine(match[1], match[2])
            for match in re.finditer(r"([^\r\n]*)(\r\n|\n|\r|$)", content)
            if match[0]
        ]
        endings = Counter(line.ending for line in source if line.ending)
        default = endings.most_common(1)[0][0] if endings else "\n"
        lines = [line.text for line in source]
        result: list[SourceLine] = []
        cursor = 0

        for number, hunk in enumerate(hunks, 1):
            try:
                index = self.find(lines, hunk.old_lines, cursor, end_of_file=hunk.end_of_file)
            except (PatchContextError, PatchAmbiguousError) as exc:
                raise type(exc)(f"Hunk {number}: {exc}") from exc

            result.extend(source[cursor:index])
            cursor = index + len(hunk.old_lines)
            ending = source[index].ending or default
            if not hunk.lines:
                # 兼容仅提供 old_lines 和 new_lines 的第一阶段调用方。
                result.extend(SourceLine(text, ending) for text in hunk.new_lines)
                continue

            for raw in hunk.lines:
                if raw.startswith("+"):
                    result.append(SourceLine(raw[1:], ending))
                    continue
                if index >= cursor or not raw.startswith((" ", "-")):
                    raise PatchContextError("Invalid hunk metadata.")
                original = source[index]
                ending = original.ending or ending
                if raw.startswith(" "):
                    result.append(original)
                index += 1
            if index != cursor:
                raise PatchContextError("Hunk source line count mismatch.")

        result.extend(source[cursor:])
        if not result:
            return ""
        # 原文件无末尾换行时，追加内容需要补齐中间的分隔符。
        body = "".join(line.text + (line.ending or default) for line in result[:-1])
        tail = (result[-1].ending or default) if source[-1].ending else ""
        return body + result[-1].text + tail
