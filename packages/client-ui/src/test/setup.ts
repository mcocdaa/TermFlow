import { afterEach, vi } from 'vitest'
import { configureLocalePreferences, LOCALE_STORAGE_KEY, setLocale, type Locale } from '../i18n'

if (typeof window !== 'undefined' && typeof window.localStorage?.getItem !== 'function') {
  const store = new Map<string, string>()
  const memoryStorage: Storage = {
    get length() {
      return store.size
    },
    clear() {
      store.clear()
    },
    getItem(key: string) {
      return store.get(key) ?? null
    },
    key(index: number) {
      return [...store.keys()][index] ?? null
    },
    removeItem(key: string) {
      store.delete(key)
    },
    setItem(key: string, value: string) {
      store.set(key, String(value))
    },
  }
  Object.defineProperty(window, 'localStorage', { value: memoryStorage, configurable: true, writable: true })
  Object.defineProperty(globalThis, 'localStorage', { value: memoryStorage, configurable: true, writable: true })
}

configureLocalePreferences({
  load() {
    const v = window.localStorage?.getItem(LOCALE_STORAGE_KEY)
    return v === 'en' || v === 'zh' ? v : null
  },
  save(loc: Locale) {
    window.localStorage?.setItem(LOCALE_STORAGE_KEY, loc)
  },
})

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

Object.defineProperty(globalThis, 'ResizeObserver', { value: ResizeObserverStub, writable: true })
Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', {
  value: vi.fn(() => ({
    fillStyle: '',
    fillRect: vi.fn(),
    getImageData: vi.fn(() => ({ data: new Uint8ClampedArray([0, 0, 0, 255]) })),
  })),
  writable: true,
})
Object.defineProperty(globalThis, 'matchMedia', {
  value: vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
  writable: true,
})

if (typeof HTMLDialogElement !== 'undefined') {
  if (!('returnValue' in HTMLDialogElement.prototype)) {
    const returnValues = new WeakMap<HTMLDialogElement, string>()
    Object.defineProperty(HTMLDialogElement.prototype, 'returnValue', {
      get(this: HTMLDialogElement) {
        return returnValues.get(this) ?? ''
      },
      set(this: HTMLDialogElement, value: string) {
        returnValues.set(this, String(value))
      },
      configurable: true,
    })
  }
  if (typeof HTMLDialogElement.prototype.showModal !== 'function') {
    Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
      value(this: HTMLDialogElement) {
        this.setAttribute('open', '')
        this.setAttribute('data-modal', 'true')
      },
      configurable: true,
      writable: true,
    })
  }
  if (typeof HTMLDialogElement.prototype.close !== 'function') {
    Object.defineProperty(HTMLDialogElement.prototype, 'close', {
      value(this: HTMLDialogElement, returnValue?: string) {
        if (returnValue !== undefined) this.returnValue = returnValue
        this.removeAttribute('open')
        this.removeAttribute('data-modal')
        this.dispatchEvent(new Event('close'))
      },
      configurable: true,
      writable: true,
    })
  }
}

if (typeof HTMLElement !== 'undefined') {
  if (typeof HTMLElement.prototype.showPopover !== 'function') {
    Object.defineProperty(HTMLElement.prototype, 'showPopover', {
      value(this: HTMLElement) {
        this.setAttribute('data-popover-open', 'true')
      },
      configurable: true,
      writable: true,
    })
  }
  if (typeof HTMLElement.prototype.hidePopover !== 'function') {
    Object.defineProperty(HTMLElement.prototype, 'hidePopover', {
      value(this: HTMLElement) {
        this.removeAttribute('data-popover-open')
      },
      configurable: true,
      writable: true,
    })
  }
}

afterEach(() => {
  setLocale('zh')
  try {
    if (typeof window.localStorage?.removeItem === 'function') {
      window.localStorage.removeItem('termflow_lang')
    }
  } catch {}
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})
