import { useContext, useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import { AuthContext } from '../../context/AuthContext';
import { Container, Form, Button, Alert, Card } from 'react-bootstrap';
import './Auth.css';

const Login = () => {
  const navigate = useNavigate();
  const { login: loginUser } = useContext(AuthContext);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setLoading(true);

    try {
      await loginUser(username, password);
      navigate('/dashboard');
    } catch (err) {
      setError(err.response?.data?.error || 'Login failed. Please try again.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="auth-page">
      <Container className="d-flex align-items-center justify-content-center min-vh-100">
        <div className="auth-container">
          <Card className="auth-card shadow-lg">
            <Card.Body className="p-5">
              {/* Header Section */}
              <div className="text-center mb-4">
                <h1 className="auth-title mb-2">🚗 Night Plate Detection</h1>
                <p className="text-muted">Sign in to your account</p>
              </div>

              {/* Error Alert */}
              {error && (
                <Alert 
                  variant="danger" 
                  dismissible 
                  onClose={() => setError('')}
                  role="alert"
                  className="mb-4"
                >
                  {error}
                </Alert>
              )}

              {/* Login Form */}
              <Form onSubmit={handleSubmit}>
                <Form.Group className="mb-3">
                  <Form.Label htmlFor="username">Username or Email</Form.Label>
                  <Form.Control
                    id="username"
                    type="text"
                    placeholder="Enter your username or email"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    required
                    aria-label="Username or Email"
                    autoComplete="username"
                  />
                </Form.Group>

                <Form.Group className="mb-4">
                  <Form.Label htmlFor="password">Password</Form.Label>
                  <Form.Control
                    id="password"
                    type="password"
                    placeholder="Enter your password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    aria-label="Password"
                    autoComplete="current-password"
                  />
                </Form.Group>

                <Button
                  variant="primary"
                  type="submit"
                  className="w-100 mb-3"
                  disabled={loading}
                  aria-busy={loading}
                >
                  <span>{loading ? 'Signing in...' : 'Sign In'}</span>
                </Button>
              </Form>

              <hr />

              {/* Footer Link */}
              <p className="text-center mb-0">
                Don't have an account?{' '}
                <Link to="/register" className="fw-bold">
                  Create one
                </Link>
              </p>
            </Card.Body>
          </Card>
        </div>
      </Container>
    </div>
  );
};

export default Login;