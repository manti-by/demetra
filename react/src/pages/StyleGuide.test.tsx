import { describe, it, expect, vi } from 'vitest';
import { render, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { MemoryRouter } from 'react-router-dom';
import StyleGuide from './StyleGuide';

vi.mock(new URL('../services/api.ts', import.meta.url).pathname, () => ({
  login: vi.fn(),
}));

const EXPECTED_ARTIFACT_LABELS = ['Linear Issue', 'Pull Request', 'Build Plan'];

function renderStyleGuide() {
  return render(
    <MemoryRouter>
      <StyleGuide />
    </MemoryRouter>,
  );
}

describe('TestStyleGuideArtifacts', () => {
  it('renders the session artifact demo links without a View prefix', () => {
    const { container } = renderStyleGuide();

    const artifacts = container.querySelector('.session-artifacts');
    expect(artifacts).not.toBeNull();

    const anchors = Array.from(artifacts!.querySelectorAll('a'));
    expect(anchors).toHaveLength(3);

    const labels = anchors.map((anchor) => anchor.textContent?.trim() ?? '');
    expect(labels).toEqual(EXPECTED_ARTIFACT_LABELS);

    const artifactsScope = within(artifacts as HTMLElement);
    for (const label of EXPECTED_ARTIFACT_LABELS) {
      expect(artifactsScope.getByRole('link', { name: label })).toBeInTheDocument();
      expect(
        artifactsScope.queryByRole('link', { name: `View ${label}` }),
      ).not.toBeInTheDocument();
    }
  });

  it('renders no View-prefixed anchor anywhere on the page', () => {
    renderStyleGuide();

    const anchors = Array.from(document.querySelectorAll('a'));
    expect(anchors.length).toBeGreaterThan(0);

    for (const anchor of anchors) {
      expect(anchor.textContent?.trim().toLowerCase().startsWith('view')).toBe(false);
    }
  });
});
