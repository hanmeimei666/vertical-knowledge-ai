@echo off
cd /d "%~dp0"
chcp 65001 >nul
echo 本地持久化操作员工作区。仅使用合法授权本地资料，严禁上传未授权资料或个人隐私。
python -B -X utf8 scripts\readiness_demo.py --workspace data/operator-workspace --authorized-local-intake --full %*
