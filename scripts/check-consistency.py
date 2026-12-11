#!/usr/bin/env python3
"""多人团队工作流 skill 的静态一致性检查。

只读，不改任何文件。查的是「各文件之间对不对得上」：
引用的文件和章节存不存在、派发模板里的节点名和角色文件里的标题一不一样、
交回格式里的状态和结论对方认不认、旧说法有没有残留。

用法：
    python3 scripts/check-consistency.py
    python3 scripts/check-consistency.py <skill 目录>
    python3 scripts/check-consistency.py --installed ~/.claude/skills/team-three-worker-workflow

--installed 顺带比对已安装的副本和被检查的目录是否逐字节一致。
发现问题时退出码为 1。
"""

import re
import sys
from pathlib import Path

ROLE_FILES = ["project-manager.md", "project-lead.md", "core-developer.md", "qa-engineer.md"]
# 只由子代理读的角色文件：里面不该再出现「主窗口」
SUBAGENT_FILES = ["project-lead.md", "core-developer.md", "qa-engineer.md"]
# README 可以缺（已安装的副本里没有它），其余都必须有
CHECKED_FILES = ["SKILL.md", "README.md"] + ["references/" + name for name in ROLE_FILES]

# (正则, 说明, 同一行里出现其中任意一种写法就放行)
STALE_PATTERNS = [
    (r"(?<![\w-])report\.md", "旧文件名 report.md（Claude Code 不让子代理新建）", ["qa-report.md"]),
    (r"三角色", "旧说法「三角色」", ["旧说法", "三角色版"]),
    (r"三个角色", "旧说法「三个角色」", []),
    (r"沿用主窗口", "旧说法「沿用主窗口的模型」", []),
]


def load(root):
    """读入要检查的文件，缺的记为 None。"""
    texts = {}
    for rel in CHECKED_FILES:
        path = root / rel
        texts[rel] = path.read_text(encoding="utf-8") if path.is_file() else None
    return texts


def blocks(text):
    """取出所有 ``` 代码块的内容。"""
    return re.findall(r"```\n(.*?)```", text, re.S)


def template_values(text, key):
    """取交回格式代码块里「<key>：a / b / c」这一行的取值，找不到返回 None。"""
    for block in blocks(text):
        found = re.search(r"^" + key + r"：(.+)$", block, re.M)
        if found:
            return [value.strip() for value in found.group(1).split(" / ") if value.strip()]
    return None


def check_files(texts):
    return [(rel, "缺少文件") for rel, text in texts.items() if text is None and rel != "README.md"]


def check_frontmatter(root, texts):
    text = texts["SKILL.md"]
    if text is None:
        return []
    found = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    if not found:
        return [("SKILL.md", "文件没有以「---」包住的头部开始")]
    front = found.group(1)
    problems = []
    if len(front) > 1024:
        problems.append(("SKILL.md", "头部 %d 字符，超过 1024 的上限" % len(front)))
    name = re.search(r"^name:[ \t]*(.+)$", front, re.M)
    desc = re.search(r"^description:[ \t]*(.+)$", front, re.M)
    if not name:
        problems.append(("SKILL.md", "头部缺 name"))
    else:
        value = name.group(1).strip()
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", value):
            problems.append(("SKILL.md", "name「%s」只能用小写字母、数字和连字符" % value))
        if len(value) > 64:
            problems.append(("SKILL.md", "name 有 %d 个字符，超过 64 的上限" % len(value)))
        if value != root.name:
            problems.append(("SKILL.md", "name「%s」和所在目录名「%s」不一致" % (value, root.name)))
    if not desc or not desc.group(1).strip():
        problems.append(("SKILL.md", "头部缺 description"))
    return problems


def check_role_files(root, texts):
    """引用到的角色文件要存在；每个角色文件都要在 SKILL.md 和 README 里登记。"""
    problems = []
    joined = "\n".join(text for text in texts.values() if text)
    for name in sorted(set(re.findall(r"references/([A-Za-z0-9_.-]+\.md)", joined))):
        if not (root / "references" / name).is_file():
            problems.append(("SKILL.md 等", "引用了不存在的文件 references/%s" % name))
    for rel in ("SKILL.md", "README.md"):
        if texts[rel] is None:
            continue
        for path in sorted((root / "references").glob("*.md")):
            if path.name not in texts[rel]:
                problems.append(("references/%s" % path.name, "没有登记在 %s 里" % rel))
    return problems


def check_see_references(texts):
    """写了「见「某标题」」的，本文件里要有这个标题。"""
    problems = []
    for rel, text in texts.items():
        if text is None:
            continue
        headings = set()
        for line in text.splitlines():
            if line.startswith("#"):
                # 去掉「（按需）」这类后缀
                headings.add(re.sub(r"^#+\s*", "", line).split("（")[0].strip())
        for lineno, line in enumerate(text.splitlines(), 1):
            for target in re.findall(r"见「([^」]+)」", line):
                if target not in headings:
                    problems.append((f"{rel}:{lineno}", "写「见「%s」」，但本文件没有这个标题" % target))
    return problems


def check_return_headings(texts):
    """经理的派发模板引用的「交回给…的内容」，要是对应角色文件里真实存在的小节。"""
    problems = []
    manager = texts["references/project-manager.md"]
    if manager is None:
        return problems
    for name in SUBAGENT_FILES:
        text = texts["references/" + name]
        if text is None:
            continue
        found = re.search(r"^## 交回给(.+?)的内容[ \t]*$", text, re.M)
        if not found:
            problems.append(("references/%s" % name, "缺「## 交回给…的内容」一节"))
            continue
        heading = "交回给" + found.group(1) + "的内容"
        templates = manager.count("references/%s" % name)
        mentions = manager.count("「%s」" % heading)
        if mentions < templates:
            problems.append((
                "references/project-manager.md",
                "派 %s 的模板有 %d 个，引用「%s」的只有 %d 处" % (name, templates, heading, mentions),
            ))
    return problems


def check_dispatch_nodes(texts):
    """派发模板里的节点名，要和对应角色文件里的「## 节点 …」标题对得上。"""
    problems = []
    manager = texts["references/project-manager.md"]
    if manager is None:
        return problems
    for block in blocks(manager):
        role = re.search(r"references/([a-z-]+\.md)", block)
        node = re.search(r"^节点：(.+)$", block, re.M)
        if not (role and node):
            continue
        target = texts.get("references/" + role.group(1))
        if target is None:
            continue
        expected = node.group(1).strip()
        if not re.search(r"^## 节点 " + re.escape(expected), target, re.M):
            problems.append((
                "references/project-manager.md",
                "模板里的「节点：%s」在 %s 里没有对应的标题" % (expected, role.group(1)),
            ))
    return problems


def check_relay_nodes(texts):
    """主管让经理转发的「节点 ④ …」，开发和 QA 的角色文件里要有同样的说法。"""
    problems = []
    lead = texts["references/project-lead.md"]
    if lead is None:
        return problems
    targets = [texts["references/" + name] or "" for name in ("core-developer.md", "qa-engineer.md")]
    seen = set()
    for lineno, line in enumerate(lead.splitlines(), 1):
        for quoted in re.findall(r"「节点 ④ ([^：」]+)", line):
            name = "节点 ④ " + quoted.strip()
            if name in seen:
                continue
            seen.add(name)
            if not any(name in target for target in targets):
                problems.append((
                    f"references/project-lead.md:{lineno}",
                    "主管让转发「%s」，开发和 QA 的角色文件里都没有这个说法" % name,
                ))
    return problems


def check_vocabulary(texts):
    """一方交回格式里的状态、结论，另一方要认：对方文件里得出现同样的写法。"""
    lead = texts["references/project-lead.md"]
    manager = texts["references/project-manager.md"]
    pairs = [
        ("项目主管的状态", "references/project-lead.md", lead, "状态", "references/project-manager.md", manager, "项目经理"),
        ("开发的状态", "references/core-developer.md", texts["references/core-developer.md"], "状态", "references/project-lead.md", lead, "项目主管"),
        ("QA 的状态", "references/qa-engineer.md", texts["references/qa-engineer.md"], "状态", "references/project-lead.md", lead, "项目主管"),
        ("QA 的结论", "references/qa-engineer.md", texts["references/qa-engineer.md"], "结论", "references/project-lead.md", lead, "项目主管"),
    ]
    problems = []
    for label, sender_file, sender, key, receiver_file, receiver, receiver_name in pairs:
        if sender is None:
            continue
        values = template_values(sender, key)
        if not values:
            problems.append((sender_file, "交回格式里找不到「%s：」这一行" % key))
            continue
        if receiver is None:
            continue
        for value in values:
            if value not in receiver:
                problems.append((receiver_file, "%s的文件里没有出现「%s」（%s）" % (receiver_name, value, label)))
    return problems


def check_stale_terms(texts):
    """旧说法残留；子代理的角色文件里不该出现「主窗口」。"""
    problems = []
    subagent_files = ["references/" + name for name in SUBAGENT_FILES]
    for rel, text in texts.items():
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for pattern, description, allowed in STALE_PATTERNS:
                if re.search(pattern, line) and not any(word in line for word in allowed):
                    problems.append((f"{rel}:{lineno}", description))
            if rel in subagent_files and "主窗口" in line:
                problems.append((f"{rel}:{lineno}", "子代理的角色文件里不该出现「主窗口」（主窗口是项目经理）"))
    return problems


def check_models(texts):
    """模型必须显式写：主管 opus，开发和 QA sonnet；派发不用 fork。"""
    problems = []
    for rel, needles in [
        ("references/project-manager.md", ["`model: opus`", "`model: sonnet`", "不要用 `fork`"]),
        ("SKILL.md", ["`model: opus`", "`model: sonnet`"]),
        ("README.md", ["`model: opus`", "`model: sonnet`"]),
    ]:
        text = texts[rel]
        if text is None:
            continue
        for needle in needles:
            if needle not in text:
                problems.append((rel, "缺少「%s」" % needle))
    return problems


def check_installed(root, installed):
    """已安装的副本和被检查的目录逐字节比对。"""
    if not installed.is_dir():
        return [("已安装副本", "目录不存在：%s" % installed)]
    problems = []
    for rel in ["SKILL.md"] + ["references/" + name for name in ROLE_FILES]:
        here, there = root / rel, installed / rel
        if not there.is_file():
            problems.append(("已安装副本", "缺少 %s" % rel))
        elif here.is_file() and here.read_bytes() != there.read_bytes():
            problems.append(("已安装副本", "%s 和被检查的目录不一致" % rel))
    return problems


def main(argv):
    root = Path(__file__).resolve().parent.parent
    installed = None
    args = argv[1:]
    index = 0
    while index < len(args):
        if args[index] == "--installed":
            if index + 1 >= len(args):
                print("--installed 后面要跟目录", file=sys.stderr)
                return 2
            installed = Path(args[index + 1]).expanduser()
            index += 2
        else:
            root = Path(args[index]).resolve()
            index += 1

    texts = load(root)
    problems = []
    problems += check_files(texts)
    problems += check_frontmatter(root, texts)
    problems += check_role_files(root, texts)
    problems += check_see_references(texts)
    problems += check_return_headings(texts)
    problems += check_dispatch_nodes(texts)
    problems += check_relay_nodes(texts)
    problems += check_vocabulary(texts)
    problems += check_stale_terms(texts)
    problems += check_models(texts)
    if installed is not None:
        problems += check_installed(root, installed)

    if problems:
        for where, message in problems:
            print(f"✗ {where}：{message}")
        print(f"发现 {len(problems)} 个问题（检查目录：{root}）")
        return 1
    note = "，已安装副本一致" if installed is not None else ""
    print(f"✓ 一致性检查通过（检查目录：{root}{note}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
