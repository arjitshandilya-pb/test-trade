@echo off
title NSE Options 7-Day Trading Bot
echo =========================================================
echo  Starting NSE Options 7-Day Bot & Dashboard Stack
echo =========================================================
cd /d "%~dp0"
python start_market_stack.py
pause

