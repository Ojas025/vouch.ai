import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

describe('test harness', () => {
  it('renders with jsdom and testing-library matchers', () => {
    render(<p role="status">harness ready</p>)
    expect(screen.getByRole('status')).toHaveTextContent('harness ready')
  })
})
