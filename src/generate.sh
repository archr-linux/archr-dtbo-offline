#!/usr/bin/env sh
# Starts the step-by-step generator. With arguments, runs the engine's
# command line: ./generate.sh /path/to/stock.dtb [OPTIONS] [-o output.dtbo]
exec python3 "$(dirname "$0")/archr_dtbo_tui.py" "$@"
