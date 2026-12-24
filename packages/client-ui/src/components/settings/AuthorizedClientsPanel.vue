<template>
  <section class="settings-panel" aria-labelledby="clients-heading">
    <div class="settings-panel-heading">
      <div>
        <p class="eyebrow">{{ t('settings.clients.eyebrow') }}</p>
        <h2 id="clients-heading">{{ t('settings.clients.heading') }}</h2>
      </div>
      <div class="page-heading-actions">
        <span class="status-chip">{{ clients.length }}</span>
        <HoverTooltip :text="t('settings.clients.authorizeNewTitle')">
          <template #default="{ triggerProps }">
            <button
              v-bind="triggerProps"
              data-action="authorize-new-client"
              class="text-button"
              type="button"
              @click="approvalOpen = true"
            >{{ t('settings.clients.authorizeNew') }}</button>
          </template>
        </HoverTooltip>
      </div>
    </div>
    <p v-if="clients.length === 0" class="empty-state">{{ t('settings.clients.empty') }}</p>
    <ul v-else class="authorized-client-list">
      <li v-for="client in clients" :key="client.client_id">
        <div><strong>{{ client.display_name }}</strong><span>{{ client.platform }} · {{ client.key_thumbprint.slice(0, 12) }}…</span><small>{{ client.scopes.join(' · ') }}</small></div>
        <button class="danger-button" type="button" @click="openRevoke(client)">{{ t('settings.clients.revoke') }}</button>
      </li>
    </ul>
    <dialog
      v-if="selected"
      ref="revokeDialogEl"
      class="native-modal dialog-panel revoke-client-dialog"
      role="alertdialog"
      aria-labelledby="revoke-client-title"
      @cancel.prevent="onCancel"
      @close="onClose"
      @click="onBackdropClick"
    >
      <div class="dialog-surface">
        <header>
          <div>
            <p class="eyebrow">{{ t('settings.clients.eyebrow') }}</p>
            <h2 id="revoke-client-title">{{ t('settings.clients.revokeTitle') }}</h2>
          </div>
          <HoverTooltip :text="t('common.close')">
            <template #default="{ triggerProps }">
              <button
                v-bind="triggerProps"
                class="icon-button icon-only"
                type="button"
                :aria-label="t('common.close')"
                @click="cancel"
              ><X :size="18" aria-hidden="true" /></button>
            </template>
          </HoverTooltip>
        </header>
        <p>{{ t('settings.clients.revokeDesc', { name: selected.display_name }) }}</p>
        <form class="security-form" @submit.prevent="removeSelected">
          <label for="revoke-admin-token">{{ t('settings.totp.adminToken') }}</label><input id="revoke-admin-token" ref="revokeInput" v-model="adminToken" type="password" autocomplete="off" required />
          <label v-if="totpEnabled" for="revoke-totp">{{ t('settings.totp.code') }}</label><input v-if="totpEnabled" id="revoke-totp" v-model="totpCode" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code" required />
          <p v-if="error" class="form-error" role="alert">{{ error }}</p>
          <div class="dialog-actions"><button type="button" class="secondary-button" @click="cancel">{{ t('common.cancel') }}</button><button type="submit" class="danger-button">{{ t('settings.clients.confirmRevoke') }}</button></div>
        </form>
      </div>
    </dialog>
    <DeviceAuthorizationApprovalDialog v-if="approvalOpen" @approved="onApproved" @closed="approvalOpen = false" />
  </section>
</template>

<script setup lang="ts">
import { X } from '@lucide/vue'
import type { NativeClientResponse } from '@termflow/client-contracts'
import { computed, onMounted, ref } from 'vue'
import { useBottomToast } from '../../composables/useBottomToast'
import { useModalDialog } from '../../composables/useModalDialog'
import { useI18n } from '../../i18n'
import { useClientRuntime } from '../../runtime'
import HoverTooltip from '../common/HoverTooltip.vue'
import DeviceAuthorizationApprovalDialog from './DeviceAuthorizationApprovalDialog.vue'

const { t, locale } = useI18n()
defineProps<{ totpEnabled: boolean }>()
const runtime = useClientRuntime()
const toast = useBottomToast()
const clients = ref<NativeClientResponse[]>([])
const selected = ref<NativeClientResponse | null>(null)
const adminToken = ref('')
const totpCode = ref('')
const errorKey = ref('')
const error = computed(() => {
  void locale.value
  return errorKey.value ? t(errorKey.value) : ''
})
const approvalOpen = ref(false)
const revokeDialogEl = ref<HTMLDialogElement | null>(null)
const revokeInput = ref<HTMLInputElement | null>(null)

const { closeDialog, onCancel, onClose, onBackdropClick } = useModalDialog({
  dialogRef: revokeDialogEl,
  open: () => selected.value !== null,
  onDismiss: cancel,
  initialFocus: () => revokeInput.value,
})

async function load() { clients.value = (await runtime.api.clients.list()).clients.filter((client) => client.revoked_at === null) }
function clearSecrets() { adminToken.value = ''; totpCode.value = ''; errorKey.value = '' }
function cancel() {
  selected.value = null
  clearSecrets()
  closeDialog(true)
}
function openRevoke(client: NativeClientResponse) {
  errorKey.value = ''
  selected.value = client
}
async function removeSelected() {
  if (selected.value === null) return
  errorKey.value = ''
  try {
    await runtime.api.clients.remove(selected.value.client_id, { adminToken: adminToken.value, ...(totpCode.value ? { totpCode: totpCode.value } : {}) })
    const removed = selected.value.client_id
    selected.value = null
    clearSecrets()
    closeDialog(true)
    clients.value = clients.value.filter((client) => client.client_id !== removed)
    toast.show({ text: t('settings.clients.revokedToast'), tone: 'success' })
  } catch {
    errorKey.value = 'settings.clients.revokeError'
  }
}
async function onApproved() { approvalOpen.value = false; await load() }
onMounted(() => { void load() })
</script>
