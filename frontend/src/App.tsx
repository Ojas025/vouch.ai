import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { gsap } from 'gsap'
import { MotionPathPlugin } from 'gsap/MotionPathPlugin'
import './App.css'

gsap.registerPlugin(MotionPathPlugin)

const flowPath = 'M92 276 H173 M243 276 H335 M401 276 H493 M558 276 H652 M720 276 H810 M876 276 H962 M1029 276 H1134 M1200 276 H1300 M1366 276 H1450'

function App() {
  const pageRef = useRef<HTMLDivElement>(null)
  const [email, setEmail] = useState('')
  const [submitted, setSubmitted] = useState(false)

  useEffect(() => {
    const context = gsap.context(() => {
      const media = gsap.matchMedia()
      media.add('(prefers-reduced-motion: no-preference)', () => {
        const intro = gsap.timeline({ defaults: { ease: 'power3.out' } })
        intro.from('.site-header', { y: -16, autoAlpha: 0, duration: 0.55 })
          .from('.hero-copy > *', { y: 18, autoAlpha: 0, duration: 0.65, stagger: 0.08 }, '-=0.3')
          .from('.architecture-frame', { y: 22, autoAlpha: 0, duration: 0.8 }, '-=0.45')
          .from('.flow-caption', { autoAlpha: 0, duration: 0.5 }, '-=0.25')

        gsap.to('.signal', {
          motionPath: { path: flowPath, align: flowPath, alignOrigin: [0.5, 0.5] },
          duration: 5.5,
          ease: 'none',
          repeat: -1,
          repeatDelay: 1,
        })
        gsap.to('.signal-halo', { scale: 1.8, autoAlpha: 0, duration: 1.2, repeat: -1, ease: 'power1.out' })
      })
      return () => media.revert()
    }, pageRef)
    return () => context.revert()
  }, [])

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (email.trim()) setSubmitted(true)
  }

  return (
    <div ref={pageRef} className="page-shell">
      <header className="site-header content-width">
        <a className="brand" href="#top" aria-label="Vouch.ai home">
          <img src="/logo.svg" alt="" width="36" height="36" />
          <span>vouch.ai</span>
        </a>
        <span className="header-note">investigation, in your flow</span>
      </header>

      <main id="top">
        <section className="hero content-width" aria-labelledby="hero-title">
          <div className="hero-copy">
            <p className="status-line"><span className="status-dot" aria-hidden="true" />currently building</p>
            <h1 id="hero-title">A clearer path from question to confidence.</h1>
            <p className="hero-description">
              Vouch turns everyday messages into grounded investigations — gathering evidence, checking what holds up, and returning a result you can trust.
            </p>
            <a className="text-link" href="#waitlist">Join the waitlist <span aria-hidden="true">↘</span></a>
          </div>
          <img className="hero-lamp" src="/lamp.svg" alt="A lamp illuminating a connected Vouch mark" width="268" height="272" />
        </section>

        <section className="architecture-section content-width" aria-labelledby="architecture-title">
          <div className="section-heading">
            <div>
              <p className="section-kicker">how it moves</p>
              <h2 id="architecture-title">One request. A whole investigation underneath.</h2>
            </div>
            <p>Send a question from the tools you already use. Vouch carries it through a measured path of preprocessing, agents, evidence, and a final verdict.</p>
          </div>

          <div className="architecture-frame">
            <img src="/themed-architecture.webp" alt="Vouch architecture showing a request flowing from messaging apps through investigation and evidence to a result" width="1503" height="640" loading="lazy" decoding="async" />
            <svg className="flow-overlay" viewBox="0 0 1503 640" aria-hidden="true" preserveAspectRatio="none">
              <path d={flowPath} pathLength="1" className="flow-track" />
              <circle className="signal-halo" cx="92" cy="276" r="10" />
              <circle className="signal" cx="92" cy="276" r="5" />
            </svg>
            <div className="flow-caption"><span className="signal-key" aria-hidden="true" />request flow <span>→</span> evidence-led result</div>
          </div>
        </section>

        <section className="waitlist content-width" id="waitlist" aria-labelledby="waitlist-title">
          <div>
            <p className="section-kicker">coming soon</p>
            <h2 id="waitlist-title">Be first in the loop.</h2>
          </div>
          {submitted ? (
            <p className="success-message" role="status">You’re on the list. We’ll be in touch.</p>
          ) : (
            <form className="waitlist-form" onSubmit={handleSubmit}>
              <label htmlFor="email">Email address</label>
              <div className="input-row">
                <input id="email" type="email" required value={email} onChange={(event) => setEmail(event.target.value)} placeholder="you@company.com" />
                <button type="submit">Join waitlist <span aria-hidden="true">↗</span></button>
              </div>
            </form>
          )}
        </section>
      </main>

      <footer className="site-footer content-width">
        <span>© 2026 Vouch.ai</span>
        <span>built for better questions</span>
      </footer>
    </div>
  )
}

export default App
