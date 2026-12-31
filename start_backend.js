const { spawn } = require('child_process');
const child = spawn('cmd', ['/c', 'cd C:\\Users\\user\\.claude\\projects\\C--Users-user-Magicsearch\\backend && python -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload'], {
    stdio: 'inherit',
    shell: true
});
console.log('Backend process spawned with PID ' + child.pid);