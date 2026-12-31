const defaultExpiry = (() => {
  const year = (new Date().getFullYear() + 2) % 100
  return `12/${String(year).padStart(2, '0')}`
})()

export function DemoCardFields({ className = 'demo-card-fields' }: { className?: string }) {
  return (
    <fieldset className={className}>
      <legend>Card details <span className="demo-delivery">Demo · no real money moves</span></legend>
      <label>Card number<input name="card_number" inputMode="numeric" autoComplete="off" required defaultValue="4242 4242 4242 4242" /></label>
      <label>Expiry (MM/YY)<input name="card_expiry" autoComplete="off" required pattern="\d{1,2}\s*/\s*\d{2,4}" defaultValue={defaultExpiry} /></label>
      <label>CVC<input name="card_cvc" inputMode="numeric" autoComplete="off" required pattern="\d{3,4}" defaultValue="123" /></label>
      <p className="demo-card-hint">Demo card payments are simulated. Use 4242 4242 4242 4242 for an approved payment or 4000 0000 0000 0002 to see a decline.</p>
    </fieldset>
  )
}
