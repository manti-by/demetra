import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { EnvSettingsModal, type EnvEntry } from './EnvSettingsModal';

const entries: EnvEntry[] = [
  { id: '1', key: 'API_KEY', value: 'secret', type: 'encrypted' },
  { id: '2', key: 'NODE_ENV', value: 'production', type: 'text' },
];

const renderModal = (loadEntries = vi.fn().mockResolvedValue(entries)) =>
  render(
    <EnvSettingsModal
      isOpen={true}
      onClose={vi.fn()}
      title="Environment"
      emptyMessage="No variables"
      loadErrorMessage="Failed to load"
      loadEntries={loadEntries}
      upsertEntry={vi.fn()}
      deleteEntry={vi.fn().mockResolvedValue(undefined)}
    />,
  );

describe('EnvSettingsModal', () => {
  it('renders each entry as a stacked list item with key, type, value and actions', async () => {
    renderModal();

    const row = (await screen.findByText('API_KEY')).closest('.env-row') as HTMLElement;

    expect(row.querySelector('.env-row-main .env-key')).toHaveTextContent('API_KEY');
    expect(row.querySelector('.env-type')).toHaveTextContent('encrypted');
    expect(row.querySelector('.env-value')).toHaveTextContent('••••••••');
    expect(row.querySelector('.env-row-actions')).not.toBeNull();
    expect(screen.getByLabelText('Edit API_KEY')).toBeInTheDocument();
    expect(screen.getByLabelText('Delete API_KEY')).toBeInTheDocument();
  });

  it('marks the edited row and form while an entry is being edited', async () => {
    renderModal();

    const key = await screen.findByText('API_KEY');
    fireEvent.click(screen.getByLabelText('Edit API_KEY'));

    expect(key.closest('.env-row')).toHaveClass('editing');
    expect(document.querySelector('.env-form-wrapper')).toHaveClass('editing');
    expect(screen.getByText(/Editing API_KEY/)).toBeInTheDocument();
  });

  it('keeps draft input when a parent re-render changes the load callback', async () => {
    const loadEntries = vi.fn().mockResolvedValue(entries);
    const { rerender } = renderModal(loadEntries);

    await screen.findByText('API_KEY');
    fireEvent.change(screen.getByPlaceholderText('Key'), {
      target: { value: 'NEW_KEY' },
    });

    expect(loadEntries).toHaveBeenCalledTimes(1);

    const nextLoadEntries = vi.fn().mockResolvedValue(entries);
    rerender(
      <EnvSettingsModal
        isOpen={true}
        onClose={vi.fn()}
        title="Environment"
        emptyMessage="No variables"
        loadErrorMessage="Failed to load"
        loadEntries={nextLoadEntries}
        upsertEntry={vi.fn()}
        deleteEntry={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByPlaceholderText('Key')).toHaveValue('NEW_KEY');
    expect(nextLoadEntries).not.toHaveBeenCalled();
  });

  it('sorts entries by key in the list', async () => {
    renderModal();

    const keys = await screen.findAllByText(/^(API_KEY|NODE_ENV)$/);

    expect(keys.map((key) => key.textContent)).toEqual(['API_KEY', 'NODE_ENV']);
  });
});
