import { describe, it, expect, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { EnvSettingsModal, type EnvEntry } from './EnvSettingsModal';

const entries: EnvEntry[] = [
  { id: '1', key: 'API_KEY', value: 'secret', type: 'encrypted' },
  { id: '2', key: 'NODE_ENV', value: 'production', type: 'text' },
];

const baseProps = {
  isOpen: true,
  onClose: vi.fn(),
  title: 'Environment',
  emptyMessage: 'No variables',
  loadErrorMessage: 'Failed to load',
  upsertEntry: vi.fn(),
  deleteEntry: vi.fn().mockResolvedValue(undefined),
};

const renderModal = (loadEntries = vi.fn().mockResolvedValue(entries)) =>
  render(<EnvSettingsModal {...baseProps} loadEntries={loadEntries} />);

const extraEntry = (key: string): EnvEntry => ({
  id: `id-${key}`,
  key,
  value: 'deferred',
  type: 'text',
});

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
};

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

  it('keeps draft input and the entry list when a refresh arrives while editing', async () => {
    const loadEntries = vi.fn().mockResolvedValue(entries);
    const { rerender } = renderModal(loadEntries);

    await screen.findByText('API_KEY');
    fireEvent.change(screen.getByPlaceholderText('Key'), {
      target: { value: 'NEW_KEY' },
    });

    const nextLoadEntries = vi.fn().mockResolvedValue([
      ...entries,
      extraEntry('DEFERRED_KEY'),
    ]);
    rerender(<EnvSettingsModal {...baseProps} loadEntries={nextLoadEntries} />);

    await waitFor(() => expect(nextLoadEntries).toHaveBeenCalledTimes(1));
    expect(screen.getByPlaceholderText('Key')).toHaveValue('NEW_KEY');
    expect(screen.queryByText('DEFERRED_KEY')).not.toBeInTheDocument();
    expect(screen.getByText('API_KEY')).toBeInTheDocument();
  });

  it('sorts entries by key in the list', async () => {
    renderModal();

    const keys = await screen.findAllByText(/^(API_KEY|NODE_ENV)$/);

    expect(keys.map((key) => key.textContent)).toEqual(['API_KEY', 'NODE_ENV']);
  });

  it('defers a refresh while a form input is focused', async () => {
    const loadEntries = vi.fn().mockResolvedValue(entries);
    const { rerender } = renderModal(loadEntries);

    await screen.findByText('API_KEY');
    fireEvent.focusIn(screen.getByPlaceholderText('Key'));

    const nextLoadEntries = vi.fn().mockResolvedValue([extraEntry('FOCUS_KEY')]);
    rerender(<EnvSettingsModal {...baseProps} loadEntries={nextLoadEntries} />);

    await waitFor(() => expect(nextLoadEntries).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('FOCUS_KEY')).not.toBeInTheDocument();
    expect(screen.getByText('NODE_ENV')).toBeInTheDocument();
  });

  it('keeps the form mounted while a background refresh is in flight', async () => {
    const loadEntries = vi.fn().mockResolvedValue(entries);
    const { rerender } = renderModal(loadEntries);

    await screen.findByText('API_KEY');
    fireEvent.change(screen.getByPlaceholderText('Key'), {
      target: { value: 'TYPED' },
    });

    rerender(
      <EnvSettingsModal
        {...baseProps}
        loadEntries={vi.fn().mockReturnValue(new Promise(() => {}))}
      />,
    );

    expect(screen.getByPlaceholderText('Key')).toHaveValue('TYPED');
    expect(screen.queryByAltText('Loading...')).not.toBeInTheDocument();
  });

  it('discards a response that resolves after a newer request', async () => {
    const first = deferred<EnvEntry[]>();
    const loadFirst = vi.fn().mockReturnValue(first.promise);
    const { rerender } = renderModal(loadFirst);

    const newer = vi.fn().mockResolvedValue([extraEntry('NEWER_KEY')]);
    rerender(<EnvSettingsModal {...baseProps} loadEntries={newer} />);
    await screen.findByText('NEWER_KEY');

    await act(async () => {
      first.resolve(entries);
      await first.promise;
    });

    expect(screen.getByText('NEWER_KEY')).toBeInTheDocument();
    expect(screen.queryByText('API_KEY')).not.toBeInTheDocument();
  });

  it('reconciles the deferred snapshot when an add succeeds', async () => {
    const upsertEntry = vi
      .fn()
      .mockResolvedValue({ id: '3', key: 'NEW_KEY', value: 'typed', type: 'text' });
    const loadEntries = vi.fn().mockResolvedValue(entries);
    const { rerender } = render(
      <EnvSettingsModal
        {...baseProps}
        loadEntries={loadEntries}
        upsertEntry={upsertEntry}
      />,
    );

    await screen.findByText('API_KEY');
    fireEvent.change(screen.getByPlaceholderText('Key'), {
      target: { value: 'NEW_KEY' },
    });
    fireEvent.change(screen.getByPlaceholderText('Value'), {
      target: { value: 'typed' },
    });

    const nextLoadEntries = vi
      .fn()
      .mockResolvedValue([...entries, extraEntry('DEFERRED_KEY')]);
    rerender(
      <EnvSettingsModal
        {...baseProps}
        loadEntries={nextLoadEntries}
        upsertEntry={upsertEntry}
      />,
    );

    await waitFor(() => expect(nextLoadEntries).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('DEFERRED_KEY')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('Add'));

    await waitFor(() =>
      expect(upsertEntry).toHaveBeenCalledWith('NEW_KEY', 'typed', 'text'),
    );
    expect(await screen.findByText('NEW_KEY')).toBeInTheDocument();
    expect(screen.getByText('DEFERRED_KEY')).toBeInTheDocument();
  });

  it('reconciles the deferred snapshot when the modal closes', async () => {
    const loadEntries = vi.fn().mockResolvedValue(entries);
    const onClose = vi.fn();
    const { rerender } = render(
      <EnvSettingsModal {...baseProps} loadEntries={loadEntries} onClose={onClose} />,
    );

    await screen.findByText('API_KEY');
    fireEvent.change(screen.getByPlaceholderText('Key'), {
      target: { value: 'TYPED' },
    });

    const nextLoadEntries = vi.fn().mockResolvedValue([extraEntry('CLOSED_KEY')]);
    rerender(
      <EnvSettingsModal {...baseProps} loadEntries={nextLoadEntries} onClose={onClose} />,
    );

    await waitFor(() => expect(nextLoadEntries).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('CLOSED_KEY')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('Close'));

    expect(onClose).toHaveBeenCalled();
    expect(screen.getByText('CLOSED_KEY')).toBeInTheDocument();
  });

  it('cancels an edit without touching the entry list', async () => {
    renderModal();

    await screen.findByText('API_KEY');
    fireEvent.click(screen.getByLabelText('Edit API_KEY'));
    fireEvent.change(screen.getByPlaceholderText('Key'), {
      target: { value: 'RENAMED' },
    });
    fireEvent.click(screen.getByText('Cancel'));

    expect(screen.queryByText(/Editing API_KEY/)).not.toBeInTheDocument();
    expect(screen.getByPlaceholderText('Key')).toHaveValue('');
    expect(screen.getByText('API_KEY')).toBeInTheDocument();
  });
});
