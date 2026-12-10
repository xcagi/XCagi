// Built-in presentation assets only: no change to catalog identity, price, or publication.
const icons = import.meta.glob('../assets/system-mod-icons/*.svg', {
  eager: true,
  query: '?url',
  import: 'default',
}) as Record<string, string>

export function systemModIconUrl(item: { pkg_id?: string; id?: string | number; artifact?: string }): string {
  if (item.artifact && item.artifact !== 'mod') return ''
  // A numeric catalog ID identifies a sale, not a package.
  const id = String(item.pkg_id || (typeof item.id === 'string' ? item.id : '') || '').trim()
  return icons[`../assets/system-mod-icons/${id}.svg`] || ''
}
