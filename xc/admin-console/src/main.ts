import { installStabilityClient } from '@host/api/sessionRefresh'
import { bootstrapAdminConsoleShellDefaults, bootstrapEditionDefaults } from '@host/constants/platformShellMode'
import { mountApplication } from '@host/mountApplication'
import './styles/adminTheme.css'

bootstrapEditionDefaults()
bootstrapAdminConsoleShellDefaults()
installStabilityClient()
document.documentElement.classList.add('xcmax-admin-shell')
void document.fonts?.load('14px FontAwesome').catch(() => undefined)
void mountApplication()
