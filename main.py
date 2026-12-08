"""DollaDollaBill - Bitcoin Private Key Finder"""

import multiprocessing
import sys


def main():
    background = "--background" in sys.argv

    from src.app import App

    app = App(background=background)
    app.run()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
