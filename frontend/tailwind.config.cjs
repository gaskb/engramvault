module.exports = {
  darkMode: 'class',
  content: ['../engramvault/web/templates/**/*.html', '../engramvault/web/static/js/*.js'],
  theme: {
    extend: {
      colors: {
        darkbg: 'var(--memoria-bg)',
        cardbg: 'var(--memoria-card-bg)',
        cardborder: 'var(--memoria-card-border)',
        accent: 'var(--theme-primary)',
        accenthover: 'var(--theme-primary-hover)',
      },
    },
  },
};
