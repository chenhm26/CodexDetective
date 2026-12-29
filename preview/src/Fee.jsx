import { formatUSD, priceHint } from './quota.mjs'

export function Fee({row,compact=false}) {
  const partial=row.partial||row.priced<row.count
  const label=(partial&&Number.isFinite(row.usd)?'≥ ':'')+formatUSD(row.usd,compact)
  return <span className={'api-fee'+(partial?' partial':'')} title={priceHint(row)}
    aria-label={'API 等值 '+label}>{label}</span>
}
