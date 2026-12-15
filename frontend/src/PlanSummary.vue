<script setup lang="ts">
import { coverageLabels, type Plan } from './contracts'

defineProps<{ plan: Plan }>()
const evidenceLabels: Record<string, string> = {
  statement: '题面', input_description: '输入说明', output_description: '输出说明', goal: '用户目标', note: '补充说明',
}
</script>

<template>
  <div class="plan-summary">
    <p>共 {{ plan.total_files }} 组 · {{ plan.judge === 'spj' ? '特殊判题，只查答案' : (plan.comparison === 'tokens' ? '按词比较' : '严格文本比较') }}</p>
    <dl class="allocation-list" aria-label="各类测试数据分配">
      <div v-for="item in plan.allocations" :key="item.category"><dt>{{ coverageLabels[item.category] }}</dt><dd>{{ item.count }} 组</dd></div>
    </dl>
    <details v-if="plan.machine_range?.edge_cases.length || plan.machine_range?.special_constraints.length">
      <summary>边界与特殊约束</summary>
      <p v-if="plan.machine_range.edge_cases.length">边界类型：{{ plan.machine_range.edge_cases.join('、') }}</p>
      <p v-for="(constraint, index) in plan.machine_range.special_constraints" :key="index">{{ constraint }}</p>
    </details>
    <details v-if="plan.range_evidence && Object.keys(plan.range_evidence).length"><summary>约束引用</summary>
      <p v-for="(item, variable) in plan.range_evidence" :key="variable"><strong>{{ variable }}</strong> · {{ evidenceLabels[item.field] ?? '资料引用' }}<br />{{ item.quote }}</p>
    </details>
  </div>
</template>
