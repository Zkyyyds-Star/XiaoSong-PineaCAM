import argparse
import logging

from .settings import load


def main():
    logger = logging.getLogger("xiaosong")
    if not logger.hasHandlers():
        logger.addHandler(logging.StreamHandler())
    logger.setLevel(logging.INFO)
    parser = argparse.ArgumentParser(description="小松智能助手 · 板端应用")
    parser.add_argument("--config")
    parser.add_argument("--menu", action="store_true")
    args = parser.parse_args()
    if args.menu:
        from .menu import main as menu

        menu()
    else:
        from .runtime import run

        run(load(args.config))


if __name__ == "__main__":
    main()
