if (window.self !== window.top) {
  const login = document.querySelector('a.google');
  if (login) {
    login.target = '_blank';
    login.rel = 'noopener';
    login.textContent = 'Continue with Google in a new tab ↗';
  }
  const connect = document.querySelector('form[action="/connect-google"]');
  if (connect) {
    const link = document.createElement('a');
    link.href = '/';
    link.target = '_blank';
    link.rel = 'noopener';
    link.textContent = 'Open dashboard in a new tab to connect Google ↗';
    connect.replaceWith(link);
  }
}
