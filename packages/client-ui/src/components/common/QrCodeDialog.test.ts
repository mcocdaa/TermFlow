import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { describe, expect, it } from 'vitest'
import { createClientUi } from '../../runtime'
import { createFakeRuntime } from '../../test/fakeRuntime'
import QrCodeDialog from './QrCodeDialog.vue'

describe('QrCodeDialog', () => {
  it('opens a native modal dialog, closes by cancel/backdrop, resets returnValue, and restores trigger focus', async () => {
    const trigger = document.createElement('button')
    document.body.append(trigger)
    trigger.focus()
    const wrapper = mount(QrCodeDialog, {
      attachTo: document.body,
      props: {
        open: true,
        title: '服务网址二维码',
        value: 'termflow://relay',
        description: '公开连接信息',
        returnFocus: trigger,
      },
      global: { plugins: [createClientUi(createFakeRuntime())] },
    })
    await nextTick()
    await flushPromises()

    const dialog = wrapper.get('dialog')
    const dialogEl = dialog.element as HTMLDialogElement
    expect(dialogEl.open).toBe(true)
    expect(dialog.attributes('role')).toBeUndefined()
    expect(dialog.attributes('aria-modal')).toBeUndefined()
    expect(dialog.classes()).toContain('qr-dialog-panel')
    expect(dialog.get('header').classes()).toContain('qr-dialog-heading')
    expect(dialog.get('.themed-qr-code').classes()).toContain('themed-qr-code')
    expect(document.activeElement).toBe(wrapper.get('[data-action="close-qr"]').element)

    dialogEl.returnValue = 'stale'
    await dialog.trigger('cancel')
    expect(dialogEl.returnValue).toBe('')
    expect(wrapper.emitted('close')).toHaveLength(1)
    await nextTick()
    expect(document.activeElement).toBe(trigger)

    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true })
    await flushPromises()
    await wrapper.get('dialog').trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(2)
    wrapper.unmount()
    trigger.remove()
  })

  it('omits description markup when concise content needs no explanation', async () => {
    const wrapper = mount(QrCodeDialog, {
      props: { open: true, title: '服务网址二维码', value: 'termflow://relay' },
      global: { plugins: [createClientUi(createFakeRuntime())] },
    })
    await flushPromises()

    const dialog = wrapper.get('dialog')
    expect(dialog.find('p').exists()).toBe(false)
    expect(dialog.attributes('aria-describedby')).toBeUndefined()
  })
})
