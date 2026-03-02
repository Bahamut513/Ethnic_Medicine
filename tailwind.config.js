// tailwind.config.js
module.exports = {
  // 核心设置：指定哪些文件中的类名需要被扫描和生成CSS
  content: [
    './templates/**/*.html', // 你的Flask HTML模板目录
    './static/src/**/*.js',  // 如果你的自定义JS文件里也有类名
    // 可以根据你的实际项目结构添加更多路径
  ],
  theme: {
    extend: {
      // 这里可以扩展主题，例如你之前定义的teal颜色
      colors: {
        teal: { 
          50: '#f0fdfa', 
          100: '#ccfbf1',
          500: '#14b8a6',
          600: '#0d9488',
          700: '#0f766e',
          900: '#134e4a'
        }
      }
    },
  },
  plugins: [
    // 引入刚刚安装的插件
    require('@tailwindcss/line-clamp'),
    // 以后可以在这里添加其他插件
  ],
}