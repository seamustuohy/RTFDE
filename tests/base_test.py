import unittest
from contextlib import contextmanager
from io import StringIO
import logging
from RTFDE.deencapsulate import DeEncapsulator

class BaseUnitTest(unittest.TestCase):

    def setUp(self):
        """Runs before EACH test method."""
        super().setUp()
        self.save_current_log_state()

    def tearDown(self):
        """Runs after EACH test method."""
        self.restore_log_state()
        super().tearDown()

    def save_current_log_state(self):
        """Saves logging in default state at start of test.
        """
        root_logger = logging.getLogger()
        self.log_state = {
            'prev_root_level': root_logger.level,
            'prev_root_handlers': list(root_logger.handlers),
            'prev_disable_level': root_logger.manager.disable,
            'named_loggers': {},  # Maps logger_name -> original level
        }

    def restore_log_state(self):
        """Restores root and all modified named loggers to their pre-test state."""
        if not getattr(self, 'log_state', None):
            return

        root_logger = logging.getLogger()
        root_logger.setLevel(self.log_state['prev_root_level'])

        # Remove and close any handlers added during the test
        for handler in list(root_logger.handlers):
            if handler not in self.log_state['prev_root_handlers']:
                root_logger.removeHandler(handler)
                handler.close()

        logging.disable(self.log_state['prev_disable_level'])

        # Restore every named logger that was modified during this test
        for name, prev_level in self.log_state['named_loggers'].items():
            logging.getLogger(name).setLevel(prev_level)

        self.log_state = {}

    def enable_named_debug_logging(self, logger_name: str):
        """Allow debug logging for one or more named loggers during a test."""
        # Fallback if a subclass overrode setUp() without calling super().setUp()
        if not getattr(self, 'log_state', None):
            self.save_current_log_state()

        log = logging.getLogger(logger_name)

        # Only record the original level the FIRST time this logger is modified
        if logger_name not in self.log_state['named_loggers']:
            self.log_state['named_loggers'][logger_name] = log.level

        logging.basicConfig(
            level=logging.DEBUG,
            format='%(asctime)s - %(levelname)s - %(message)s',
        )
        logging.disable(logging.NOTSET)
        log.setLevel(logging.DEBUG)

    def disable_named_debug_logging(self, logger_name: str):
        """Restore a specific named logger back to its pre-test default level."""
        if not getattr(self, 'log_state', None):
            return

        if logger_name in self.log_state['named_loggers']:
            orig_level = self.log_state['named_loggers'].pop(logger_name)
            logging.getLogger(logger_name).setLevel(orig_level)

    def replace_text_in_template(self, path, replacement,
                            rep_str=b"REPLACE_FROM_HEADER_HERE",
                            string=None):
        if path is not None:
            with open(path, 'rb') as fp:
                raw_rtf = fp.read()
        else:
            raw_rtf = string
        rep_rtf = raw_rtf.replace(rep_str, replacement)
        return rep_rtf

    def check_deencapsulate_validity(self, data,
                                     expect_error=None,
                                     name="test",
                                     print_error=False):
        """Helper to check if a test input raises or doesn't raise an error."""
        found_error = None
        try:
            output = DeEncapsulator(data)
            output.deencapsulate()
        except Exception as _e:
            found_error = _e
            if print_error is True:
                import traceback
                traceback.print_exception(type(found_error),
                                          found_error,
                                          found_error.__traceback__)
        # output.deencapsulate()
        if expect_error is not None:
            if found_error is None:
                self.fail("Expected {} but DeEncapsulator finished without error on {}.".format(expect_error, name))
            if not isinstance(found_error, expect_error):
                self.fail('Unexpected error {} from DeEncapsulator for {}.'.format(found_error, name))
        else:
            if found_error is not None:
                self.fail('Error {} raised by DeEncapsulator for {}, But, it should not have raised an error.'.format(type(found_error), name))
