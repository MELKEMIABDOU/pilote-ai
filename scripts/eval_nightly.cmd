@echo off
rem Evaluation de nuit (Planificateur de taches Windows). Voir README, "Evaluation de nuit".
cd /d "%~dp0.."
if not exist outputs\eval mkdir outputs\eval
uv run python -m scripts.eval_nightly %* >> outputs\eval\nightly.log 2>&1
