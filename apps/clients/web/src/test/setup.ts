import { afterEach, vi } from 'vitest'

function createStorage(): Storage {
  const values = new Map<string, string>()
  return {
    get length() { return values.size },
    clear: () => values.clear(),
    getItem: (key) => values.get(key) ?? null,
    key: (index) => [...values.keys()][index] ?? null,
    removeItem: (key) => { values.delete(key) },
    setItem: (key, value) => { values.set(key, String(value)) },
  }
}

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

Object.defineProperty(globalThis, 'ResizeObserver', { value: ResizeObserverStub, writable: true })
Object.defineProperty(globalThis, 'localStorage', { value: createStorage(), writable: true })
Object.defineProperty(globalThis, 'sessionStorage', { value: createStorage(), writable: true })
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
  localStorage.clear()
  sessionStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})
