import React from "react";

export function HomePage() {
  return <main><h1>Fixture dashboard</h1></main>;
}

export function UsersPage() {
  return <section id="users"><h2>Users</h2></section>;
}

export function ProjectsPage() {
  return <section id="projects"><h2>Projects</h2></section>;
}

export default function App() {
  return (
    <div className="app">
      <Route path="/" element={<HomePage />} />
      <Route path="/users" element={<UsersPage />} />
      <Route path="/projects" element={<ProjectsPage />} />
    </div>
  );
}
