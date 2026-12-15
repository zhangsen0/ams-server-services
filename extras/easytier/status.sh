#!/bin/bash
exec "$(dirname "$0")/etctl" status "$@"
