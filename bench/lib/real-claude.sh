#!/bin/sh
# The binary ask-session forks through during a benchmark run.
#
# Benchmark sessions run ask-session with CLAUDE_CONFIG_DIR pointed at the
# isolated bench state dir, so links/inbox/log stay out of the user's real
# config. But a fork needs the *real* config dir: that is where authentication
# lives and where the seeded transcript it resumes was written. Dropping the
# override on the way into claude satisfies both.
exec env -u CLAUDE_CONFIG_DIR "${BENCH_REAL_CLAUDE:-claude}" "$@"
