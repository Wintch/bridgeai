#!/usr/bin/env python3
"""Runs the selftest of gateways_add_person.py (what a new person's stack receives from the one it is copied from), so that
run_selftests.sh, which picks tests by their name, runs it too."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gateways_add_person  # noqa: E402

sys.exit(gateways_add_person.selftest())
