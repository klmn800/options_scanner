' Earnings Module launcher (PRD 0015): runs the daily earnings task headless.
'
' Starts "python strategies\earnings_intel\earnings_module.py" with its console hidden.
' Output goes to logs\earnings_module_YYYYMMDD.log. When there is research to do, the
' module opens the Earnings Researcher in its own visible window.
' Runs in both Simple and full mode; it does not depend on main.py.
'
' Task Scheduler (\!Earnings Module, weekdays 06:00):
'     wscript.exe "E:\options_scanner\scheduled_tasks\start_earnings_module.vbs"
' Manual:  wscript scheduled_tasks\start_earnings_module.vbs

Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
CreateObject("WScript.Shell").Run "cmd /c cd /d """ & root & """ && python strategies\earnings_intel\earnings_module.py", 0, False
