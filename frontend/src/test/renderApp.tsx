import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { App } from '../App';

/** 以 MemoryRouter 渲染完整 App（含 AuthProvider / RequireAuth / AppShell / 路由）。 */
export function renderApp(initialPath = '/incidents') {
  return render(
    <MemoryRouter
      initialEntries={[initialPath]}
      future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
    >
      <App />
    </MemoryRouter>,
  );
}
