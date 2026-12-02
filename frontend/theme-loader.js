(function () {
	try {
		const m = document.cookie.match(/(?:^|;\s*)theme=(dark|light)/);
		const saved = localStorage.getItem('darkMode');
		const isDark = m ? m[1] === 'dark' : saved !== null ? saved === 'true' : Boolean(window.matchMedia?.('(prefers-color-scheme: dark)').matches);
		document.documentElement.setAttribute('data-theme', isDark ? 'dark' : 'light');
	} catch {
		document.documentElement.setAttribute('data-theme', 'light');
	}
	try {
		const hasToken = !!localStorage.getItem('auth_token');
		let style = document.getElementById('auth-ui-style');
		if (!style) {
			style = document.createElement('style');
			style.id = 'auth-ui-style';
			document.head.appendChild(style);
		}
		style.textContent = hasToken
			? '#authContainer,.auth-buttons,a[href="login.html"],a[href="/login.html"],a[href="register.html"],a[href="/register.html"],.login-btn,.register-btn,.auth-btn.login-btn,.auth-btn.register-btn{display:none!important;visibility:hidden!important}#userMenu,.user-menu{display:block!important;visibility:visible!important}'
			: '#authContainer,.auth-buttons{display:flex!important;visibility:visible!important}a[href="login.html"],a[href="/login.html"],a[href="register.html"],a[href="/register.html"],.login-btn,.register-btn,.auth-btn.login-btn,.auth-btn.register-btn{display:inline-block!important;visibility:visible!important}#userMenu,.user-menu{display:none!important;visibility:hidden!important}';
	} catch {}
})();
