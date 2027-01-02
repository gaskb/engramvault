async function handleLogin(e) {
    e.preventDefault();
    const password = document.getElementById('login-password').value;
    const errBox = document.getElementById('login-error');
    errBox.classList.add('hidden');
    try {
        const bootstrap = document.getElementById('bootstrap-token');
        const headers = { 'Content-Type': 'application/json' };
        const payload = { password };
        if (bootstrap) {
            headers.Authorization = 'Bearer ' + bootstrap.value.trim();
            payload.agent_policy = document.getElementById('bootstrap-agent-policy').value;
        }
        const res = await fetch(bootstrap ? '/api/auth/bootstrap' : '/api/auth/login', {
            method: 'POST',
            headers,
            body: JSON.stringify(payload),
        });
        if (res.ok) {
            window.location.href = '/';
        } else {
            let msg = 'Invalid password. Please try again.';
            try {
                const data = await res.json();
                if (data && typeof data.detail === 'string' && data.detail) {
                    msg = data.detail;
                }
            } catch (_) {
                // Keep default error message
            }
            errBox.innerText = msg;
            errBox.classList.remove('hidden');
        }
    } catch (err) {
        errBox.innerText = 'Network error: ' + err;
        errBox.classList.remove('hidden');
    }
}

document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('login-form');
    if (form) {
        form.addEventListener('submit', handleLogin);
    }
});
