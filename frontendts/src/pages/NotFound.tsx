import { useNavigate } from 'react-router-dom';
import { Button } from '@/components/ui/button';
import { usePageTitle } from '@/hooks/usePageTitle';

const NotFound = () => {
  const navigate = useNavigate();
  usePageTitle('There is no page here');
  return (
    <div className="flex min-h-[60vh] w-full flex-col items-center justify-center gap-4 px-6 text-center">
      <h1 className="m-0 text-[20px] font-bold">There is no page here</h1>
      <p className="m-0 max-w-[44ch] text-[15px] leading-relaxed text-fg-soft">
        The address may be mistyped, or the map was deleted or is no longer shared with you.
      </p>
      <div className="flex gap-3">
        <Button onClick={() => navigate('/')} className="cursor-pointer">
          All your maps
        </Button>
        <Button onClick={() => navigate(-1)} variant="outline" className="cursor-pointer">
          Go back
        </Button>
      </div>
    </div>
  );
};

export default NotFound;
