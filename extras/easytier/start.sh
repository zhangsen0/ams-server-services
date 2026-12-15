#!/bin/bash
# 兼容旧习惯：etctl start
exec "$(dirname "$0")/etctl" start "$@"
