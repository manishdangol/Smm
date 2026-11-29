"""Allow ``python -m smm ...`` in addition to the installed console script."""

from smm.cli import main

if __name__ == "__main__":
    main()
