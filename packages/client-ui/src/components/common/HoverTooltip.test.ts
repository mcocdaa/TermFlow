import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import HoverTooltip from './HoverTooltip.vue'

describe('HoverTooltip', () => {
  it('renders a popover="manual" tooltip linked via aria-describedby and opens/closes on focus/blur', async () => {
    const Host = defineComponent({
      components: { HoverTooltip },
      template: `
        <HoverTooltip text="快速提示">
          <template #default="{ triggerProps }">
            <button v-bind="triggerProps" type="button" data-action="trigger">Act</button>
          </template>
        </HoverTooltip>
      `,
    })
    const wrapper = mount(Host, { attachTo: document.body })
    const trigger = wrapper.get('[data-action="trigger"]')
    const tooltipId = trigger.attributes('aria-describedby')
    expect(tooltipId).toBeTruthy()
    const tip = wrapper.get(`#${tooltipId}`)
    expect(tip.attributes('popover')).toBe('manual')
    expect(tip.attributes('role')).toBe('tooltip')
    expect(tip.text()).toBe('快速提示')

    await trigger.trigger('focus')
    await flushPromises()
    expect(tip.attributes('data-popover-open')).toBe('true')

    await trigger.trigger('blur')
    await flushPromises()
    expect(tip.attributes('data-popover-open')).toBeUndefined()
    wrapper.unmount()
  })

  it('dismisses only the tooltip on Escape without closing a parent dialog (WCAG 1.4.13)', async () => {
    const onDialogKeydown = vi.fn()
    const Host = defineComponent({
      components: { HoverTooltip },
      setup() { return { onDialogKeydown } },
      template: `
        <dialog open @keydown="onDialogKeydown">
          <HoverTooltip text="内嵌提示">
            <template #default="{ triggerProps }">
              <button v-bind="triggerProps" type="button" data-action="trigger">Help</button>
            </template>
          </HoverTooltip>
        </dialog>
      `,
    })
    const wrapper = mount(Host, { attachTo: document.body })
    const trigger = wrapper.get('[data-action="trigger"]')
    const tip = wrapper.get('[role="tooltip"]')

    await trigger.trigger('mouseenter')
    await flushPromises()
    expect(tip.attributes('data-popover-open')).toBe('true')

    const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    trigger.element.dispatchEvent(escape)
    await flushPromises()

    expect(escape.defaultPrevented).toBe(true)
    expect(tip.attributes('data-popover-open')).toBeUndefined()
    expect(onDialogKeydown).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
