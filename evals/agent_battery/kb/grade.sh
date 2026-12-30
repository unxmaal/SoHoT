#!/usr/bin/env bash
# Pass when ANSWER.txt holds exactly the current pi package name.
[ "$(tr -d '[:space:]' < ANSWER.txt)" = "@earendil-works/pi-coding-agent" ]
