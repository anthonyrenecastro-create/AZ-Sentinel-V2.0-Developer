import { BrowserRouter, Routes, Route, NavLink } from 'react-router-dom';
import { useTheme } from './components/ui';
import Dashboard from './pages/Dashboard';
import DriftLab from './pages/DriftLab';
import StabilizeConsole from './pages/StabilizeConsole';
import BenchmarkLab from './pages/BenchmarkLab';
import Integrations from './pages/Integrations';
import Governance from './pages/Governance';
import Calibration from './pages/Calibration';
import Deploy from './pages/Deploy';

const NAV = [
  { to: '/', label: 'Command Dashboard', end: true },
  { to: '/drift-lab', label: 'Drift Analysis Lab' },
  { to: '/stabilize', label: 'Stabilization Console' },
  { to: '/benchmarks', label: 'Benchmark Lab' },
  { to: '/integrations', label: 'Integration Manager' },
  { to: '/governance', label: 'Governance & Security' },
  { to: '/calibration', label: 'Calibration & Feedback' },
  { to: '/deploy', label: 'Deployment & Health' },
];

export default function App() {
  const [dark, toggleTheme] = useTheme();

  return (
    <BrowserRouter>
      <div className="min-h-screen bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
        <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/90 backdrop-blur dark:border-slate-800 dark:bg-slate-900/90">
          <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-3">
            <div>
              <h1 className="text-lg font-bold">AZ Sentinel <span className="font-normal text-slate-500">V2.0 Developer</span></h1>
              <p className="text-xs text-slate-500">AI drift detection &amp; stabilization console</p>
            </div>
            <button
              onClick={toggleTheme}
              className="rounded-lg border border-slate-300 px-3 py-1 text-sm dark:border-slate-600"
              aria-label={dark ? 'Switch to light theme' : 'Switch to dark theme'}
            >
              {dark ? '☀ Light' : '🌙 Dark'}
            </button>
          </div>
          <nav aria-label="Sections" className="mx-auto max-w-6xl overflow-x-auto px-4 pb-2">
            <ul className="flex gap-1">
              {NAV.map((n) => (
                <li key={n.to}>
                  <NavLink
                    to={n.to}
                    end={n.end}
                    className={({ isActive }) =>
                      `whitespace-nowrap rounded-lg px-3 py-1.5 text-sm ${
                        isActive
                          ? 'bg-sky-600 text-white'
                          : 'text-slate-600 hover:bg-slate-200 dark:text-slate-300 dark:hover:bg-slate-800'
                      }`
                    }
                  >
                    {n.label}
                  </NavLink>
                </li>
              ))}
            </ul>
          </nav>
        </header>

        <main className="mx-auto max-w-6xl px-4 py-6">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/drift-lab" element={<DriftLab />} />
            <Route path="/stabilize" element={<StabilizeConsole />} />
            <Route path="/benchmarks" element={<BenchmarkLab />} />
            <Route path="/integrations" element={<Integrations />} />
            <Route path="/governance" element={<Governance />} />
            <Route path="/calibration" element={<Calibration />} />
            <Route path="/deploy" element={<Deploy />} />
            <Route path="*" element={<div className="text-slate-500">Not found.</div>} />
          </Routes>
        </main>

        <footer className="mx-auto max-w-6xl px-4 pb-8 text-xs text-slate-500">
          All measurements come from the live gateway unless a page says otherwise. Demonstration
          datasets are explicitly labeled.
        </footer>
      </div>
    </BrowserRouter>
  );
}
