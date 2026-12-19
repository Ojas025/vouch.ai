import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { gsap } from 'gsap'
import { MotionPathPlugin } from 'gsap/MotionPathPlugin'
import './App.css'

gsap.registerPlugin(MotionPathPlugin)

const flowPath = 'M92 276 H173 M243 276 H335 M401 276 H493 M558 276 H652 M720 276 H810 M876 276 H962 M1029 276 H1134 M1200 276 H1300 M1366 276 H1450'

function VectorField({ className = '' }: { className?: string }) {
  return (
    <svg className={`vector-field ${className}`} viewBox="0 0 620 420" aria-hidden="true" preserveAspectRatio="none">
      <path d="M74 0v420M0 96h620M466 0v420" className="vector-rule" />
      <path d="M74 0 252 268 74 420 0 420V96ZM466 0 358 268l108 152h154V96Z" className="vector-beam" />
      <path d="M252 268h106M252 268 184 326h128l68-58M358 268l68 58" className="vector-path" />
      <circle cx="252" cy="268" r="5" className="vector-node" />
      <circle cx="358" cy="268" r="5" className="vector-node" />
      <path d="M514 62h42M535 41v42M38 342h24M50 330v24" className="vector-cross" />
    </svg>
  )
}

const workflowFrames = [
  'message-1.png', 'message-2.png', 'message-3.png', 'message-4.png',
  'apk-1.png', 'apk-2.png', 'apk-3.png', 'apk-4.png',
]

function PhoneWorkflowDemo() {
  const demoRef = useRef<HTMLElement>(null)

  useEffect(() => {
    const context = gsap.context(() => {
      const frames = gsap.utils.toArray<HTMLElement>('.workflow-frame')
      const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
      gsap.set(frames, { autoAlpha: 0, y: reducedMotion ? 0 : 10 })
      gsap.set(frames[reducedMotion ? 3 : 0], { autoAlpha: 1, y: 0 })
      if (reducedMotion) return

      const loop = gsap.timeline({ repeat: -1, repeatDelay: 0.6 })
      frames.forEach((frame, index) => {
        const next = frames[(index + 1) % frames.length]
        const hold = index === 3 || index === 7 ? 2.8 : index === 2 || index === 6 ? 1.8 : 1.4
        loop.to({}, { duration: hold })
          .to(next, { autoAlpha: 1, y: 0, duration: 0.48, ease: 'power2.out' })
          .to(frame, { autoAlpha: 0, y: -10, duration: 0.48, ease: 'power2.out' }, '<')
      })

      gsap.to('.workflow-signal', { x: 8, y: -10, duration: 1.6, yoyo: true, repeat: -1, ease: 'sine.inOut' })
    }, demoRef)
    return () => context.revert()
  }, [])

  return (
    <section ref={demoRef} className="workflow-section content-width" aria-labelledby="workflow-title">
      <VectorField className="workflow-field" />
      <div className="workflow-stage">
        <span className="workflow-signal" aria-hidden="true" />
        {workflowFrames.map((frame, index) => (
          <img key={frame} className="workflow-frame" src={`/workflows/${frame}`} alt="" aria-hidden="true" width="300" height="610" decoding="async" style={{ opacity: index === 0 ? 1 : 0 }} />
        ))}
        <p className="workflow-caption">illustrative investigation flow</p>
      </div>
      <div className="workflow-copy">
        <p className="section-kicker">inside the conversation</p>
        <h2 id="workflow-title">Evidence, without leaving the conversation.</h2>
        <p>Send a message or document from the tools you already use. Vouch checks the signal, traces what supports it, and replies with a verdict you can understand.</p>
      </div>
    </section>
  )
}

function LandingPage() {
  const pageRef = useRef<HTMLDivElement>(null)
  const [email, setEmail] = useState('')
  const [waitlistState, setWaitlistState] = useState<'idle' | 'submitting' | 'success' | 'error'>('idle')
  const [waitlistMessage, setWaitlistMessage] = useState('')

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
    if (!email.trim() || waitlistState === 'submitting') return

    setWaitlistState('submitting')
    setWaitlistMessage('')
    fetch('/v1/waitlist', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email: email.trim() }),
    })
      .then(async (response) => {
        const payload = await response.json().catch(() => ({}))
        if (!response.ok) throw new Error(payload.message || 'Could not join the waitlist.')
        setWaitlistState('success')
        setWaitlistMessage(payload.message || 'You’re on the list. We’ll be in touch.')
      })
      .catch((error: Error) => {
        setWaitlistState('error')
        setWaitlistMessage(error.message || 'Could not join the waitlist. Try again.')
      })
  }

  return (
    <div ref={pageRef} className="page-shell">
      <header className="site-header content-width">
        <a className="brand" href="#top" aria-label="Vouch.ai home">
          <img src="/logo.svg" alt="" width="52" height="52" />
          <span>vouch.ai</span>
        </a>
        <nav className="site-nav" aria-label="Primary navigation">
          <span className="header-note">investigation, in your flow</span>
          <a className="github-link" href="https://github.com/Ojas025/vouch.ai" target="_blank" rel="noreferrer">GitHub <span aria-hidden="true">↗</span></a>
        </nav>
      </header>

      <main id="top">
        <section className="hero content-width" aria-labelledby="hero-title">
          <VectorField className="hero-field" />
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

        <section className="features-section content-width" aria-labelledby="features-title">
          <VectorField className="features-field" />
          <div className="features-intro">
            <p className="section-kicker">why vouch</p>
            <h2 id="features-title">A second set of eyes for the messages that matter.</h2>
          </div>
          <div className="feature-grid">
            <article className="feature-item">
              <span className="feature-mark" aria-hidden="true">↗</span>
              <h3>Meet people where they are</h3>
              <p>Forward a message, link, or file from the channels your team already uses.</p>
            </article>
            <article className="feature-item">
              <span className="feature-mark" aria-hidden="true">◇</span>
              <h3>Follow the evidence</h3>
              <p>Vouch checks the details behind a claim and keeps uncertainty visible.</p>
            </article>
            <article className="feature-item">
              <span className="feature-mark" aria-hidden="true">✓</span>
              <h3>Return a useful verdict</h3>
              <p>Get a concise answer with the reasoning you need to decide what happens next.</p>
            </article>
          </div>
        </section>

        <section className="architecture-section content-width" aria-labelledby="architecture-title">
          <VectorField className="architecture-field" />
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

        <section className="how-it-works content-width" aria-labelledby="how-title">
          <VectorField className="how-field" />
          <div className="section-heading">
            <div>
              <p className="section-kicker">what happens next</p>
              <h2 id="how-title">A request becomes a result you can reason about.</h2>
            </div>
            <p>Vouch keeps the useful parts of a technical investigation under the surface, while making its path and limits clear to the person asking the question.</p>
          </div>
          <div className="process-flow">
            <article className="process-step">
              <span className="process-index">01</span>
              <h3>Receive</h3>
              <p>Ask from WhatsApp, Telegram, or the web. Vouch normalizes the request and keeps it tied to its original context.</p>
            </article>
            <span className="process-connector" aria-hidden="true">→</span>
            <article className="process-step">
              <span className="process-index">02</span>
              <h3>Investigate</h3>
              <p>It forms hypotheses, gathers sources, and checks evidence through tools governed by explicit policies and budgets.</p>
            </article>
            <span className="process-connector" aria-hidden="true">→</span>
            <article className="process-step">
              <span className="process-index">03</span>
              <h3>Return</h3>
              <p>You get a result that separates what is supported, uncertain, or unsupported — with evidence kept in view.</p>
            </article>
          </div>
        </section>

        <PhoneWorkflowDemo />

        <section className="waitlist content-width" id="waitlist" aria-labelledby="waitlist-title">
          <VectorField className="waitlist-field" />
          <div>
            <p className="section-kicker">coming soon</p>
            <h2 id="waitlist-title">Be first in the loop.</h2>
          </div>
          {waitlistState === 'success' ? (
            <p className="success-message" role="status">{waitlistMessage}</p>
          ) : (
            <form className="waitlist-form" onSubmit={handleSubmit} aria-busy={waitlistState === 'submitting'}>
              <label htmlFor="email">Email address</label>
              <div className="input-row">
                <input id="email" type="email" required value={email} onChange={(event) => { setEmail(event.target.value); setWaitlistState('idle') }} placeholder="you@company.com" aria-describedby="waitlist-message" />
                <button type="submit" disabled={waitlistState === 'submitting'}>{waitlistState === 'submitting' ? 'Joining…' : 'Join waitlist'} <span aria-hidden="true">↗</span></button>
              </div>
              <p id="waitlist-message" className={waitlistState === 'error' ? 'form-message form-error' : 'form-message'} role={waitlistState === 'error' ? 'alert' : undefined}>{waitlistMessage}</p>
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

function InvestigationPage() {
  return (
    <div className="investigation-page">
      <header className="investigation-header content-width">
        <a className="brand" href="/" aria-label="Vouch.ai home">
          <img src="/logo.svg" alt="" width="52" height="52" />
          <span>vouch.ai</span>
        </a>
        <span className="header-note">investigation workspace</span>
      </header>

      <main className="investigation-shell content-width">
        <section className="investigation-compose" aria-labelledby="investigation-title">
          <p className="section-kicker">new investigation</p>
          <h1 id="investigation-title">What should Vouch investigate?</h1>
          <form onSubmit={(event) => event.preventDefault()}>
            <label htmlFor="investigation-message">Message</label>
            <textarea id="investigation-message" name="message" required placeholder="Describe the claim, message, or question to investigate." />
            <label className="attachment-input" htmlFor="investigation-attachment">
              <span>Attachment</span>
              <input id="investigation-attachment" name="attachment" type="file" accept=".pdf,.docx,.png,.jpg,.jpeg" />
            </label>
            <button type="submit">Start investigation <span aria-hidden="true">↗</span></button>
          </form>
        </section>

        <section className="progress-panel" aria-labelledby="progress-title" aria-live="polite">
          <div>
            <p className="section-kicker">progress</p>
            <h2 id="progress-title">No investigation running.</h2>
          </div>
          <p>Submit a message or attachment to see investigation updates here.</p>
          <div className="progress-track" aria-hidden="true"><span /></div>
        </section>
      </main>
    </div>
  )
}

function App() {
  return ['/investigate', '/investigate/'].includes(window.location.pathname) ? <InvestigationPage /> : <LandingPage />
}

export default App
