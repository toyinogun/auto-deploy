"""Entry point. Claude Code launches this over stdio."""

from mcp_server.tools import server


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
