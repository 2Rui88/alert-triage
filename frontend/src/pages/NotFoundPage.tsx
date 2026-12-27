import { Link } from 'react-router-dom';
import { Brand } from '../components/Brand';
import { Icon } from '../components/Icon';
import { useDocumentTitle } from '../hooks/useDocumentTitle';

/** 未匹配路由的兜底页：不泄露任何业务数据，仅提供返回事件中心的入口。 */
export function NotFoundPage() {
  useDocumentTitle('页面不存在');
  return (
    <main id="main-content" className="fullpage">
      <div className="fullpage__card">
        <Brand />
        <div className="fullpage__state">
          <span className="fullpage__state-icon" aria-hidden="true">
            <Icon name="search" size={26} />
          </span>
          <h1 className="fullpage__title">页面不存在</h1>
          <p className="fullpage__desc">
            你访问的页面不存在或已被移动。请返回事件中心继续查看事件与诊断报告。
          </p>
          <Link to="/incidents" className="btn btn--primary">
            <Icon name="arrow-left" size={16} />
            返回事件中心
          </Link>
        </div>
      </div>
    </main>
  );
}

export default NotFoundPage;
