import type { Answer, Question } from './contracts'

/** Infer recommended answers from the planning goal text (model/user intent already in the goal). */
export function suggestClarification(questions: Question[], goal = ''): Record<string, Answer> {
  const text = goal.trim()
  const out: Record<string, Answer> = {}
  for (const question of questions) {
    if (question.kind === 'number' && question.id === 'total_files') {
      // Prefer explicit counts ("生成 50 组"); ignore range bounds like "15–200 组".
      const hit = text.match(/(?:共|一共|总计|生成|规划|准备|需要)\s*(\d{1,3})\s*组/)
        ?? text.match(/(?<![\d–\-])(\d{1,3})\s*组(?!\s*[–\-~到至])/)
      const fallback = Math.min(question.max_value, Math.max(question.min_value, 50))
      let value = hit ? Number(hit[1]) : fallback
      if (!Number.isInteger(value)) value = fallback
      out[question.id] = Math.min(question.max_value, Math.max(question.min_value, value))
      continue
    }
    if (question.kind === 'multi' && question.id === 'coverage') {
      const picked: string[] = []
      if (/小规模|最小|样例|tiny|small/i.test(text)) picked.push('small')
      if (/边界|极值|上限|下限|edge|bound/i.test(text)) picked.push('boundary')
      if (/随机|random/i.test(text)) picked.push('random')
      if (/压力|最大|极限|stress|满载/i.test(text)) picked.push('stress')
      const fallback = question.options.map(option => option.value).slice(0, Math.max(question.min_choices, 2))
      const values = (picked.length ? picked : fallback).filter(value =>
        question.options.some(option => option.value === value))
      out[question.id] = values.slice(0, question.max_choices)
      continue
    }
    if (question.kind === 'single' && question.id === 'comparison') {
      out[question.id] = /严格|精确|逐行|按行|byte|strict/i.test(text) ? 'strict' : 'tokens'
      continue
    }
    if (question.kind === 'single' && question.id === 'judge') {
      if (/交互|interactive/i.test(text)) out[question.id] = 'interactive'
      else if (/special\s*judge|\bspj\b|特判/i.test(text)) out[question.id] = 'spj'
      else out[question.id] = 'standard'
      continue
    }
    if (question.kind === 'text' && question.id === 'note') {
      out[question.id] = '无'
      continue
    }
    if (question.kind === 'number') out[question.id] = question.min_value
    else if (question.kind === 'text') out[question.id] = '无'
    else if (question.kind === 'single') out[question.id] = question.options[0]?.value ?? ''
    else out[question.id] = question.options.slice(0, question.min_choices).map(option => option.value)
  }
  return out
}

export function labelAnswer(question: Question, value: Answer | undefined): string {
  if (value == null) return '未填'
  if (question.kind === 'number') return String(value)
  if (question.kind === 'text') return String(value)
  if (question.kind === 'single') {
    return question.options.find(option => option.value === value)?.label ?? String(value)
  }
  if (!Array.isArray(value)) return String(value)
  return value.map(item => question.options.find(option => option.value === item)?.label ?? item).join('、') || '未选'
}
