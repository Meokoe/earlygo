/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        canvas: '#0f0f0f',
        cloud: '#f6f5ee',
        ink: '#eef0f2',
        muted: '#c5c9d0',
        focus: '#1d9bf0',
      },
      fontFamily: {
        sans: ['"Noto Sans SC Variable"', 'sans-serif'],
        brand: ['Kalam', '"Noto Sans SC Variable"', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
