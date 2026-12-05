@echo off
set "OC_OPTIMIZE_NATIVE=%~dp0native"
"%~dp0oc-optimize\oc-optimize.exe" %*
