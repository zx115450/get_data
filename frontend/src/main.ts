import { createApp, h } from 'vue'
import { ElAlert, ElButton, ElCheckbox, ElConfigProvider, ElInput, ElPopconfirm } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/es/components/alert/style/css'
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/checkbox/style/css'
import 'element-plus/es/components/input/style/css'
import 'element-plus/es/components/popconfirm/style/css'
import App from './App.vue'
import 'katex/dist/katex.min.css'
import './styles.css'

const app = createApp({ render: () => h(ElConfigProvider, { locale: zhCn }, () => h(App)) })
app.component('ElAlert', ElAlert)
app.component('ElButton', ElButton)
app.component('ElCheckbox', ElCheckbox)
app.component('ElInput', ElInput)
app.component('ElPopconfirm', ElPopconfirm)
app.mount('#app')
