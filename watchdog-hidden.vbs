' Run the existing WhaleAstrBot watchdog with no visible console window.
' Same interpreter, same script, same working directory; wait for exit code.
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "D:\whale-astrbot"
rc = sh.Run("""D:\whale-astrbot\venv\Scripts\python.exe"" ""D:\whale-astrbot\watchdog.py""", 0, True)
WScript.Quit rc
