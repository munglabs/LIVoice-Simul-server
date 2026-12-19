"""Start the gateway using environment configuration."""
import logging

from aiohttp import web

from .config import ConfigError, load_config
from .server import create_app


def main() -> None:
    try:
        config = load_config()
    except ConfigError as exc:
        raise SystemExit(str(exc)) from None
    logging.basicConfig(level=config.log_level)
    web.run_app(create_app(config), host=config.host, port=config.port, access_log=None)


if __name__ == '__main__':
    main()
