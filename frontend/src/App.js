import { useEffect } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { ConfigProvider } from './context/ConfigContext';
import Login from './components/Auth/Login';
import Register from './components/Auth/Register';
import Dashboard from './components/Dashboard/Dashboard';
import 'bootstrap/dist/css/bootstrap.min.css';
import './App.css';
import './components/Auth/Auth.css';
import './components/Dashboard/Dashboard.css';

/**
 * Protected Route Component
 * Checks if user is authenticated before rendering component
 */
const ProtectedRoute = ({ children }) => {
  try {
    // Check if authenticated
    const authToken = localStorage.getItem('authToken');
    
    if (!authToken) {
      return <Navigate to="/login" replace />;
    }
    
    return children;
  } catch (err) {
    console.error('Protected route error:', err);
    return <Navigate to="/login" replace />;
  }
};

/**
 * Main App Component
 * Wraps entire application with providers
 * Sets up routing
 */
function App() {
  useEffect(() => {
    // Check for valid auth token on app load
    const token = localStorage.getItem('authToken');
    
    if (token) {
      try {
        // Basic JWT validation
        const parts = token.split('.');
        if (parts.length !== 3) {
          localStorage.removeItem('authToken');
        }
      } catch (err) {
        console.error('Token validation error:', err);
        localStorage.removeItem('authToken');
      }
    }
  }, []);

  return (
    <AuthProvider>
      <ConfigProvider>
        <BrowserRouter>
          <Routes>
            {/* Public Routes */}
            <Route path="/login" element={<Login />} />
            <Route path="/register" element={<Register />} />
            
            {/* Protected Routes */}
            <Route
              path="/dashboard"
              element={
                <ProtectedRoute>
                  <Dashboard />
                </ProtectedRoute>
              }
            />
            
            {/* Default Route */}
            <Route path="/" element={<Navigate to="/dashboard" replace />} />
            
            {/* 404 Route */}
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Routes>
        </BrowserRouter>
      </ConfigProvider>
    </AuthProvider>
  );
}

export default App;
