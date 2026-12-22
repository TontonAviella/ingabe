import { Toaster as Sonner, ToasterProps } from 'sonner';

/** Short messages at the top of the page, in the app's own colours whatever the computer is set to. */
const Toaster = (props: ToasterProps) => (
  <Sonner
    theme="dark"
    className="toaster group"
    toastOptions={{ actionButtonStyle: { background: 'var(--color-caramel)', color: 'var(--color-canvas)' } }}
    style={
      {
        '--normal-bg': 'var(--popover)',
        '--normal-text': 'var(--popover-foreground)',
        '--normal-border': 'var(--border)',
      } as React.CSSProperties
    }
    {...props}
  />
);

export { Toaster };
