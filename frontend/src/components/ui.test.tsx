import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { RiskBadge, DriftBar, ErrorBox, Loading } from './ui';

describe('RiskBadge', () => {
  it.each(['green', 'yellow', 'red'] as const)('renders %s label in uppercase', (level) => {
    render(<RiskBadge level={level} />);
    expect(screen.getByText(level.toUpperCase())).toBeInTheDocument();
  });

  it('falls back to yellow styling for unknown levels', () => {
    const { container } = render(<RiskBadge level="mauve" />);
    expect(container.querySelector('span')?.className).toContain('amber');
  });
});

describe('DriftBar', () => {
  it('renders the score with three decimals and a progressbar', () => {
    render(<DriftBar score={0.7177} />);
    expect(screen.getByText('0.718')).toBeInTheDocument();
    const bar = screen.getByRole('progressbar');
    expect(bar).toHaveAttribute('aria-valuenow', '72');
  });

  it('colors the bar red at or above the red threshold', () => {
    const { container } = render(<DriftBar score={0.5} />);
    expect(container.querySelector('.bg-red-500')).not.toBeNull();
  });

  it('colors the bar green below the yellow threshold', () => {
    const { container } = render(<DriftBar score={0.1} />);
    expect(container.querySelector('.bg-emerald-500')).not.toBeNull();
  });
});

describe('ErrorBox and Loading', () => {
  it('ErrorBox exposes the message as an alert', () => {
    render(<ErrorBox error="engine unreachable" />);
    expect(screen.getByRole('alert')).toHaveTextContent('engine unreachable');
  });

  it('Loading exposes a status role', () => {
    render(<Loading />);
    expect(screen.getByRole('status')).toBeInTheDocument();
  });
});
