// Keep the original desktop identity as the single source of truth.
// Vite emits fingerprinted assets under the actual market/widget build base,
// rather than relying on an independently published legacy public URL.
import femaleAvatar from '../../../../../xc/frontend/public/ai-butler-female-avatar-v1.png?url'
import maleAvatar from '../../../../../xc/frontend/public/ai-butler-male-avatar-v1.jpg?url'

export function assistantAvatarUrl(male = false): string {
  return male ? maleAvatar : femaleAvatar
}
