import type { InjectionKey } from 'vue'

export type RailOption = {
  id: string
  label: string
  hint?: string
  disabled?: boolean
  recommend?: boolean
}

export type ChoiceRailModel = {
  id: string
  question: string
  hint?: string
  /** Primary button verb, e.g. 填入 / 创建规划 / 开始 */
  actionLabel?: string
  options: RailOption[]
  disabled?: boolean
  confirm: (id: string) => void
}

export type ChoiceRailApi = {
  set: (model: ChoiceRailModel | null) => void
}

export const choiceRailKey: InjectionKey<ChoiceRailApi> = Symbol('choiceRail')
