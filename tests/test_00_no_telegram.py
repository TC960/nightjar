"""No test may reach a real Telegram bot.

Discovery imports test modules in name order, so this one loads first and the
guard below is in place for the whole run. Before it existed, a suite run
could send a real Telegram message reading "brief": the runner tests stub the
brief text but not the send, and `.env` may hold a live token.

The network entry point `_call` (every send) is replaced. Tests that exercise
`jobbot.telegram` patch `_call` themselves; that still works, and the guard is
restored when their patch ends. Tests of `_call` itself take the real function
from `telegram._UNGUARDED` and mock `requests.post`. `jobbot.telegram` has a
second, code-level guard of its own for single-module runs that skip this file.
"""
import os
import unittest

from jobbot import telegram

for _name in telegram.TOKEN_VARS + telegram.CHAT_VARS:
    os.environ.pop(_name, None)


def _refuse(method, data, files=None):
    return False, f"network disabled in tests (Telegram {method})"


# Kept so the unit tests of _call can still run the real code against a
# mocked requests.post. Set once: a second import must not stash the stub.
if not hasattr(telegram, "_UNGUARDED"):
    telegram._UNGUARDED = {"_call": telegram._call}

telegram._call = _refuse


class TestGuard(unittest.TestCase):
    def test_telegram_is_unreachable(self):
        self.assertFalse(telegram.configured())
        self.assertEqual(telegram._call("sendMessage", {})[0], False)

    def test_entry_point_is_the_refusing_stub(self):
        # By name: a second import of this module installs an equal stub.
        self.assertEqual(telegram._call.__name__, "_refuse")

    def test_optional_notify_is_silent_and_false_when_unconfigured(self):
        self.assertFalse(telegram.notify("hello"))


if __name__ == "__main__":
    unittest.main()
