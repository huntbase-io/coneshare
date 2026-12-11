import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.unmock('../../brand/brand.config');

const { GateLayout } = await import('../../components/viewer/GateLayout');
const { DocumentViewerHeader } = await import('../../components/viewer/DocumentViewerHeader');
await import('../../i18n');
await import('../../brand/copy');

describe('Huntbase brand layer', () => {
  it('gives the access gate an Ink band with the lockup and no vendor credit', () => {
    const { container } = render(
      <GateLayout publicMeta={{ target_type: 'dataroom', target_name: 'Room', owner_name: 'Owner' }}>
        <div />
      </GateLayout>
    );
    const band = container.querySelector('header[data-brand-band]');
    expect(band).not.toBeNull();
    expect(band.querySelector('img[data-brand-logo]')).toHaveAttribute('src', '/brand/huntbase-lockup-white.svg');
    expect(container.querySelector('[data-brand-gate]')).not.toBeNull();
    expect(screen.queryByRole('link', { name: 'Coneshare' })).not.toBeInTheDocument();
    expect(screen.getAllByText('Huntbase').length).toBeGreaterThan(0);
    expect(screen.getByText('Confidential data room')).toBeInTheDocument();
  });

  it('puts the lockup in the viewer header band', () => {
    const { container } = render(<DocumentViewerHeader brandName="Huntbase" brandLogoUrl="/media/room-logo.png" />);
    const band = container.querySelector('header[data-brand-band]');
    expect(band).not.toBeNull();
    expect(band.querySelector('img')).toHaveAttribute('src', '/brand/huntbase-lockup-white.svg');
  });

  it('shows a wide room logo at full width in place of the name', () => {
    render(
      <GateLayout publicMeta={{ resolved_brand_logo_url: 'https://example.com/lockup.png', target_name: 'Room' }} showAccessOwnerCard={false}>
        <div />
      </GateLayout>
    );
    const logo = screen.getByAltText('Huntbase logo');
    Object.defineProperty(logo, 'naturalWidth', { value: 2400 });
    Object.defineProperty(logo, 'naturalHeight', { value: 525 });
    fireEvent.load(logo);
    expect(logo).toHaveClass('w-auto');
    // Only the band's (visually hidden) name remains; the card shows the lockup alone.
    expect(screen.getAllByText('Huntbase')).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'About Huntbase' })).toHaveAttribute('href', 'https://www.huntbase.io');
  });
});
