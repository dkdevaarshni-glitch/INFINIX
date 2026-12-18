/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Plus Jakarta Sans"', 'Inter', 'ui-sans-serif', 'system-ui', 'sans-serif'],
      },
      colors: {
        canteen: {
          bg: '#F6F5FF',
          surface: '#FFFFFF',
          primary: '#7C3AED',
          'primary-dark': '#4F46E5',
          secondary: '#0284C7',
          sidebar: '#1E1B4B',
          ink: '#0F172A',
          muted: '#64748B',
        },
      },
      boxShadow: {
        soft: '0 4px 20px -2px rgba(79, 70, 229, 0.08), 0 2px 6px -1px rgba(15, 23, 42, 0.04)',
      },
    },
  },
  plugins: [],
};
