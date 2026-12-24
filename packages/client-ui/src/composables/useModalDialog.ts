import { nextTick, onBeforeUnmount, onMounted, watch, type Ref } from 'vue'

export interface UseModalDialogOptions {
  dialogRef: Ref<HTMLDialogElement | null>
  open: () => boolean
  onDismiss?: () => void
  initialFocus?: () => HTMLElement | null
  returnFocus?: () => HTMLElement | null
  backdropDismiss?: () => boolean
}

/**
 * Coordinates a native modal `<dialog>` opened strictly via `showModal()`.
 * Resets `returnValue = ""` on close and restores trigger focus without
 * manual Tab focus-trap boilerplate.
 */
export function useModalDialog(options: UseModalDialogOptions) {
  let activeDialog: HTMLDialogElement | null = null
  let previousFocus: HTMLElement | null = options.open()
    ? (options.returnFocus?.() ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null))
    : null
  let mounted = false

  function restoreTriggerFocus() {
    const target = options.returnFocus?.() ?? previousFocus
    previousFocus = null
    if (target?.isConnected) target.focus()
  }

  function closeDialog(restore = true) {
    const dialog = activeDialog ?? options.dialogRef.value
    activeDialog = null
    if (dialog) {
      if (dialog.open) dialog.close('')
      dialog.returnValue = ''
    }
    if (restore) void nextTick(restoreTriggerFocus)
  }

  async function openDialog() {
    if (!mounted) return
    if (previousFocus === null) {
      previousFocus = options.returnFocus?.() ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null)
    }
    await nextTick()
    if (!options.open()) return
    const dialog = options.dialogRef.value
    if (!dialog) return
    activeDialog = dialog
    dialog.returnValue = ''
    if (!dialog.open) dialog.showModal()
    const target = options.initialFocus?.()
    if (target) target.focus()
  }

  function onCancel(event: Event) {
    event.preventDefault()
    options.onDismiss?.()
  }

  function onClose() {
    const dialog = options.dialogRef.value ?? activeDialog
    if (dialog) dialog.returnValue = ''
  }

  function onBackdropClick(event: MouseEvent) {
    if ((options.backdropDismiss?.() ?? true) && event.target === options.dialogRef.value) {
      options.onDismiss?.()
    }
  }

  watch(options.open, (isOpen, wasOpen) => {
    if (!mounted) return
    if (isOpen) {
      if (!wasOpen) {
        previousFocus = options.returnFocus?.() ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null)
      }
      void openDialog()
    } else if (wasOpen) {
      closeDialog(true)
    }
  })

  onMounted(() => {
    mounted = true
    if (options.open()) void openDialog()
  })

  onBeforeUnmount(() => {
    mounted = false
    const hadDialog = activeDialog !== null || Boolean(options.dialogRef.value?.open)
    const dialog = activeDialog ?? options.dialogRef.value
    activeDialog = null
    if (dialog) {
      if (dialog.open) dialog.close('')
      dialog.returnValue = ''
    }
    if (hadDialog) restoreTriggerFocus()
  })

  return {
    closeDialog,
    onCancel,
    onClose,
    onBackdropClick,
  }
}
