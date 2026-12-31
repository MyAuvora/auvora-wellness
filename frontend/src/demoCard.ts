import type { DemoCard } from './api'

export function readDemoCard(form: FormData): DemoCard {
  const [month = '', year = ''] = String(form.get('card_expiry') ?? '').split('/').map((part) => part.trim())
  const fullYear = year.length === 2 ? 2000 + Number(year) : Number(year)
  return {
    number: String(form.get('card_number') ?? ''),
    exp_month: Number(month),
    exp_year: fullYear,
    cvc: String(form.get('card_cvc') ?? ''),
  }
}
