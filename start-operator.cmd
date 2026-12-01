@echo off
cd /d "%~dp0"
echo Persistent local operator workspace. Use authorized local material only. Do not upload unauthorized material or personal information.
python -B -X utf8 scripts\readiness_demo.py --workspace data/operator-workspace --authorized-local-intake --full %*
