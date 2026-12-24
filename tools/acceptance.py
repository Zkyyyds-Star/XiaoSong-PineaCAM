"""用临时数据库回放多角色验收。无需开发板、模型密钥或网络。"""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_acceptance import AcceptanceTests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="列出可用场景")
    parser.add_argument("--trace", action="store_true", help="显示虚构对话、角色和播报时间")
    parser.add_argument("cases", nargs="*", help="指定一个或多个场景，默认全部运行")
    args = parser.parse_args()

    cases = {
        method.removeprefix("test_"): AcceptanceTests(method)
        for method in unittest.defaultTestLoader.getTestCaseNames(AcceptanceTests)
    }
    if args.list:
        for name, case in cases.items():
            print(f"{name:16} {case.shortDescription()}")
        return 0
    unknown = set(args.cases) - cases.keys()
    if unknown:
        parser.error("未知场景 " + "、".join(sorted(unknown)) + "，请用 --list 查看场景名")

    print("小松多角色验收 · 临时三库 · 模拟身份与时钟 · 不访问真实设备或云端")
    suite = unittest.TestSuite()
    for name in dict.fromkeys(args.cases or cases):
        case = cases[name]
        if args.trace:
            case.trace = print
        suite.addTest(case)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
