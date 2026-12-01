"""隐私门禁：公开仓库不得含本机用户名/绝对路径。

背景：README 的 MCP 配置示例、UE 路径笔记、考试产物都曾把本机家目录
路径写进已跟踪文件并推到公开仓库。本测试扫描所有已跟踪的纯文本文件，
发现个人路径即失败。模式串在运行时拼接，避免守卫自身成为泄露源。
"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 运行时拼接：源码里不出现完整明文，守卫自己不能成为个人信息来源
_username = "wj" + "ujing"
PERSONAL_PATTERNS = (
    "/Users/" + _username,
    "/home/" + _username,
    "C:\\Users\\" + _username,
    _username + "@",
    "1361683" + "218",  # GitHub 账号名（仓库 URL 已公开，文档正文不必重复）
)

# 二进制 / 生成产物跳过
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".glb", ".bin", ".hdr", ".ktx2", ".mp4"}


def tracked_text_files() -> list[Path]:
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=ROOT, stderr=subprocess.DEVNULL
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    names = [n for n in out.split(b"\0") if n]
    return [ROOT / n.decode("utf-8", "replace") for n in names
            if Path(n.decode("utf-8", "replace")).suffix.lower() not in SKIP_SUFFIXES]


class TestNoPersonalPaths(unittest.TestCase):
    def test_no_personal_paths_in_tracked_files(self):
        hits = []
        for path in tracked_text_files():
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                for pat in PERSONAL_PATTERNS:
                    if pat in line:
                        rel = path.relative_to(ROOT)
                        hits.append(f"{rel}:{lineno} 含 {pat}")
        self.assertFalse(hits, "公开仓库发现个人信息，请改成占位路径：\n" + "\n".join(hits[:20]))

    def test_grade_exam_prints_relative_path(self):
        """根因守卫：考试报告输出不得是绝对路径（会被 verify_all 收进 raw）。"""
        src = (ROOT / "tools" / "grade_exam.py").read_text(encoding="utf-8")
        self.assertIn("relative_to(ROOT)", src,
                      "grade_exam 报告路径必须转相对，否则 raw 字段泄露本机路径")


if __name__ == "__main__":
    unittest.main()
