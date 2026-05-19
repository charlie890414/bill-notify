"""Tests for runtime logging configuration."""

import logging

from bill_notify.main import configure_logging


def test_verbose_logging_keeps_third_party_loggers_quiet():
    root_logger = logging.getLogger()
    app_logger = logging.getLogger("bill_notify")
    main_logger = logging.getLogger("bill_notify.main")
    saved_handlers = list(root_logger.handlers)
    saved_root_level = root_logger.level
    saved_app_level = app_logger.level
    saved_main_level = main_logger.level

    try:
        configure_logging(verbose=True)

        assert logging.getLogger("bill_notify").getEffectiveLevel() == logging.DEBUG
        assert logging.getLogger("urllib3").getEffectiveLevel() == logging.INFO
    finally:
        root_logger.handlers = saved_handlers
        root_logger.setLevel(saved_root_level)
        app_logger.setLevel(saved_app_level)
        main_logger.setLevel(saved_main_level)
