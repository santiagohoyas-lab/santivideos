import subprocess
proc = subprocess.Popen(
    [r'C:\Users\user\AppData\Local\Programs\Python\Python315\python.exe', 
     r'C:\Users\user\.claude\projects\C--Users-user-Magicsearch\backend\main.py'],
    cwd=r'C:\Users\user\.claude\projects\C--Users-user-Magicsearch\backend',
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE
)
print(f'PID: {proc.pid}')
print(f'Running: {proc.poll() is None}')
