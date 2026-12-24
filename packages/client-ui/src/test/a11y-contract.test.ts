import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import ClosePaneDialog from '../components/terminal/ClosePaneDialog.vue'

describe('accessibility contracts', () => {
  it('opens a native modal dialog, resets returnValue on close, and restores focus to the invoker', async () => {
    const invoker = document.createElement('button')
    document.body.append(invoker)
    invoker.focus()
    const wrapper = mount(ClosePaneDialog, { attachTo: document.body, props: { paneId: '%1', paneName: 'Shell' } })
    await flushPromises()
    const dialog = wrapper.get('dialog[role="alertdialog"]')
    const dialogEl = dialog.element as HTMLDialogElement
    expect(dialogEl.open).toBe(true)
    expect(dialog.attributes('aria-modal')).toBeUndefined()
    expect(document.activeElement?.textContent).toContain('取消')

    dialogEl.returnValue = 'stale'
    await dialog.trigger('cancel')
    await flushPromises()
    expect(dialogEl.returnValue).toBe('')
    expect(wrapper.emitted('cancel')).toHaveLength(1)
    expect(document.activeElement).toBe(invoker)

    wrapper.unmount()
    invoker.remove()
  })
})
