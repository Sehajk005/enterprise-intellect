export function FormError({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p
      role="alert"
      className="mt-3 text-sm leading-5 font-medium text-destructive"
    >
      {message}
    </p>
  );
}
