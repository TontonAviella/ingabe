import React from 'react';
import { trackError } from '../lib/analytics';
import { reportBrowserError } from '../lib/browserErrors';

interface ErrorBoundaryProps {
  children: React.ReactNode;
  /** The name of a part that may break by itself while the rest of the page goes on. Without it, the page broke. */
  part?: string;
}

interface ErrorBoundaryState {
  hasError: boolean;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    console.error('[ErrorBoundary] Caught error:', error, errorInfo);
    trackError('react_error_boundary', error, {
      component_stack_count: errorInfo.componentStack?.split('\n').filter(Boolean).length ?? 0,
    });
    // The screen that crashed: the first component in React's stack.
    const where =
      errorInfo.componentStack
        ?.split('\n')
        .find((line) => line.trim())
        ?.trim() ?? '';
    reportBrowserError('react_crash', error, where);
  }

  render() {
    if (!this.state.hasError) return this.props.children;
    const { part } = this.props;
    const Title = part ? 'h3' : 'h2';
    return (
      <div
        role="alert"
        className={
          part
            ? 'flex flex-col gap-3 px-1 py-2 text-fg'
            : 'flex min-h-[50vh] w-full flex-col items-center justify-center gap-4 p-8 text-center text-fg'
        }
      >
        <div className="flex max-w-sm flex-col gap-2">
          <Title className={`m-0 font-bold ${part ? 'text-[15px]' : 'text-[20px]'}`}>{part ?? 'This page'} stopped working</Title>
          <p className="m-0 text-[14px] leading-snug text-fg-soft">
            What went wrong was reported to Ingabe. Loading the page again usually brings it back.
          </p>
        </div>
        <div className="flex items-center gap-5">
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="min-h-11 cursor-pointer rounded-[10px] bg-caramel px-4 text-[14px] font-semibold text-canvas hover:bg-caramel-hi"
          >
            Load it again
          </button>
          {/* a page that breaks each time it loads must not hold anyone: the address is asked for afresh */}
          {!part && (
            <a href="/" className="inline-flex min-h-11 items-center text-[14px] font-semibold text-caramel">
              All your maps
            </a>
          )}
        </div>
      </div>
    );
  }
}
