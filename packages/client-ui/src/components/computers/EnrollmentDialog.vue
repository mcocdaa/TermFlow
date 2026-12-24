<template>
  <dialog
    v-if="open"
    ref="dialogEl"
    class="native-modal dialog-panel"
    aria-labelledby="enrollment-title"
    @cancel.prevent="onCancel"
    @close="onClose"
    @click="onBackdropClick"
  >
    <div class="dialog-surface">
      <header>
        <h2 id="enrollment-title">{{ t('computers.enrollment.title') }}</h2>
        <HoverTooltip :text="t('common.close')">
          <template #default="{ triggerProps }">
            <button
              v-bind="triggerProps"
              data-action="close-enrollment"
              class="icon-button icon-only"
              type="button"
              :aria-label="t('common.close')"
              @click="close"
            ><X :size="18" aria-hidden="true" /></button>
          </template>
        </HoverTooltip>
      </header>
      <p v-if="message" role="alert" class="form-error">{{ message }}</p>
      <form v-if="!code" class="enrollment-create-form" @submit.prevent="create()">
        <label for="enrollment-computer-name">{{ t('computers.enrollment.nameLabel') }}</label>
        <input id="enrollment-computer-name" ref="nameInput" v-model="displayName" name="computer-name" type="text" maxlength="128" :placeholder="t('computers.enrollment.namePlaceholder')" autocomplete="off" required />
        <button data-action="create-code" class="primary-button" type="submit" :disabled="busy || !displayName">{{ busy ? t('computers.enrollment.creating') : t('computers.enrollment.create') }}</button>
      </form>
      <div v-else class="enrollment-secret">
        <p class="warning-text">{{ t('computers.enrollment.warning', { seconds: secondsRemaining }) }}</p>
        <section data-enrollment-field="code" class="enrollment-field">
          <h3>{{ t('computers.enrollment.codeHeading') }}</h3>
          <output class="registration-code" :aria-label="t('computers.enrollment.codeAria')">{{ code }}</output>
        </section>
        <section data-enrollment-field="command" class="enrollment-field">
          <div class="enrollment-field-heading">
            <h3>{{ t('computers.enrollment.commandHeading') }}</h3>
            <HoverTooltip :text="t('computers.enrollment.commandHelpText')">
              <template #default="{ triggerProps }">
                <button
                  v-bind="triggerProps"
                  data-help="login-command"
                  class="icon-button icon-only"
                  type="button"
                  :aria-label="t('computers.enrollment.commandHelpAria')"
                >
                  <CircleHelp :size="17" aria-hidden="true" />
                </button>
              </template>
            </HoverTooltip>
          </div>
          <code class="login-command">{{ command }}</code>
        </section>
        <button ref="copyButton" data-action="copy-command" class="primary-button enrollment-copy-button" type="button" @click="copy"><Copy :size="17" aria-hidden="true" />{{ copied ? t('common.copied') : t('computers.enrollment.copyCommand') }}</button>
      </div>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import { CircleHelp, Copy, X } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { ApiError, safeMessageFor, type ApiErrorKind } from '@termflow/client-core'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'
import { useClientRuntime } from '../../runtime'
import HoverTooltip from '../common/HoverTooltip.vue'

const { t, locale } = useI18n()
const emit = defineEmits<{ closed: []; added: [] }>()
const runtime = useClientRuntime()
const open = ref(true)
const busy = ref(false)
const copied = ref(false)
const displayName = ref('')
const code = ref<string | null>(null)
const command = ref('')
const expiresAt = ref<number | null>(null)
const now = ref(runtime.clock.now())
const errorState = ref<{ type: 'api'; kind: ApiErrorKind } | { type: 'key'; key: string } | null>(null)
const message = computed(() => {
  void locale.value
  if (errorState.value === null) return ''
  return errorState.value.type === 'api' ? safeMessageFor(errorState.value.kind) : t(errorState.value.key)
})
const dialogEl = ref<HTMLDialogElement | null>(null)
const nameInput = ref<HTMLInputElement | null>(null)
const copyButton = ref<HTMLButtonElement | null>(null)
let timer: unknown | null = null
let enrollmentPollTimer: unknown | null = null
let pollingEnrollment = false
let baselineComputerIds = new Set<string>()

const secondsRemaining = computed(() => expiresAt.value === null ? 0 : Math.max(0, Math.ceil((expiresAt.value - now.value) / 1000)))
function stopTimer() { if (timer !== null) runtime.clock.clearInterval(timer); timer = null }
function stopEnrollmentPolling() { if (enrollmentPollTimer !== null) runtime.clock.clearInterval(enrollmentPollTimer); enrollmentPollTimer = null }
function clearSecret() { code.value = null; command.value = ''; expiresAt.value = null; copied.value = false; stopTimer(); stopEnrollmentPolling() }

const { closeDialog, onCancel, onClose, onBackdropClick } = useModalDialog({
  dialogRef: dialogEl,
  open: () => open.value,
  onDismiss: close,
  initialFocus: () => nameInput.value,
})

function close() {
  clearSecret()
  open.value = false
  closeDialog(true)
  emit('closed')
}

function startTimer() {
  stopTimer()
  timer = runtime.clock.setInterval(() => {
    now.value = runtime.clock.now()
    if (secondsRemaining.value > 0) return
    clearSecret()
    if (open.value) void create(true)
  }, 250)
}
async function pollForEnrollment() {
  if (pollingEnrollment || !open.value || !code.value) return
  pollingEnrollment = true
  try {
    const result = await runtime.api.computers.list()
    if (!open.value || !code.value) return
    const added = result.computers.find((computer) => !baselineComputerIds.has(computer.installation_id) && computer.display_name === displayName.value)
    if (added === undefined) return
    clearSecret()
    open.value = false
    closeDialog(true)
    emit('added')
  } catch (error) { if (open.value) errorState.value = error instanceof ApiError ? { type: 'api', kind: error.kind } : { type: 'key', key: 'computers.enrollment.pollError' } }
  finally { pollingEnrollment = false }
}
function startEnrollmentPolling() {
  stopEnrollmentPolling()
  enrollmentPollTimer = runtime.clock.setInterval(() => { void pollForEnrollment() }, 1000)
}
function validName(value: string) {
  return value.length >= 1 && value.length <= 128 && !/[\u0000-\u001f\u007f-\u009f]/.test(value)
}
async function create(automatic = false) {
  if (busy.value || !open.value) return
  if (!validName(displayName.value)) {
    errorState.value = { type: 'key', key: 'computers.enrollment.nameInvalid' }
    return
  }
  busy.value = true
  errorState.value = null
  try {
    const baseline = await runtime.api.computers.list()
    if (!open.value) return
    baselineComputerIds = new Set(baseline.computers.map((computer) => computer.installation_id))
    const enrollment = await runtime.api.computers.createEnrollment(displayName.value)
    if (!open.value) return
    code.value = enrollment.token
    command.value = enrollment.login_command
    expiresAt.value = new Date(enrollment.expires_at).getTime()
    now.value = runtime.clock.now()
    copied.value = false
    startTimer()
    startEnrollmentPolling()
    if (!automatic) void nextTick(() => copyButton.value?.focus())
  } catch (error) { errorState.value = error instanceof ApiError ? { type: 'api', kind: error.kind } : { type: 'key', key: automatic ? 'computers.enrollment.refreshError' : 'computers.enrollment.createError' } }
  finally { busy.value = false }
}
async function copy() { if (!command.value) return; await runtime.clipboard.writeText(command.value); copied.value = true }
onBeforeUnmount(() => { open.value = false; clearSecret() })
</script>
