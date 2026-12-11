import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { LinksTable } from '../../../components/documents/LinksTable';
import * as api from '../../../services/api';
import { toast } from 'sonner';

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('../../../services/api', () => ({
  duplicateShareLink: vi.fn(),
  generateShareLinkPreview: vi.fn(),
  updateShareLink: vi.fn(),
}));

const link = {
  id: 'link_1',
  slug: 'slug-1',
  name: 'First look',
  view_count: 0,
  created_at: new Date().toISOString(),
  is_active: true,
  recent_view_sessions: [],
};

const renderTable = (props = {}) =>
  render(
    <LinksTable
      links={[link]}
      onEditLink={vi.fn()}
      onDeleteLink={vi.fn()}
      onManagePermissions={vi.fn()}
      contextType="dataroom"
      {...props}
    />,
    { wrapper: MemoryRouter }
  );

describe('Duplicate link action', () => {
  beforeEach(() => vi.clearAllMocks());

  it('duplicates the link and refreshes the list', async () => {
    api.duplicateShareLink.mockResolvedValue({ data: { id: 'link_2', name: 'First look (copy)' } });
    const onLinkUpdate = vi.fn();
    renderTable({ onLinkUpdate });

    await userEvent.click(screen.getByRole('button', { name: /actions/i }));
    await userEvent.click(await screen.findByRole('menuitem', { name: /duplicate link/i }));

    await waitFor(() => expect(api.duplicateShareLink).toHaveBeenCalledWith('link_1'));
    expect(toast.success).toHaveBeenCalledWith('Link duplicated as "First look (copy)".');
    expect(onLinkUpdate).toHaveBeenCalledWith();
  });

  it('shows an error when duplication fails', async () => {
    api.duplicateShareLink.mockRejectedValue(new Error('nope'));
    renderTable({ onLinkUpdate: vi.fn() });

    await userEvent.click(screen.getByRole('button', { name: /actions/i }));
    await userEvent.click(await screen.findByRole('menuitem', { name: /duplicate link/i }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not duplicate the link.'));
  });

  it('is not offered where the list cannot be refreshed', async () => {
    renderTable();
    await userEvent.click(screen.getByRole('button', { name: /actions/i }));
    await screen.findByRole('menuitem', { name: /edit/i });
    expect(screen.queryByRole('menuitem', { name: /duplicate link/i })).not.toBeInTheDocument();
  });
});
